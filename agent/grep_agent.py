import json
import re
import subprocess
import sys
import time
from pathlib import Path
from langfuse import get_client

import anthropic
from dotenv import load_dotenv
from agent.search_tool import search_comments


MODEL = "claude-haiku-5-5"
MAX_STEPS = 15
MAX_MATCHES = 20
WINDOW = 150
MAX_LS_ENTRIES = 100
MAX_READ_LINES = 30
MAX_OUTPUT_CHARS = 8000
COMMAND_TIMEOUT = 10

DATA_DIR = Path("data/threads").resolve()

LOG_PATH = Path("data/runs/grep_rag_agent_10_steps.jsonl")
MAX_SUBMIT = 20

def load_comment_ids() -> set[int]:
    ids = set()
    for path in DATA_DIR.glob("*.txt"):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\[(\d+)\]", line)
            if match:
                ids.add(int(match.group(1)))
    return ids


COMMENT_IDS = load_comment_ids()

def safe_path(name: str) -> Path:
    path = (DATA_DIR / name).resolve()
    if not path.is_relative_to(DATA_DIR):
        raise ValueError(f"path outside data folder: {name}")
    return path


def cut(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n... [output cut at {MAX_OUTPUT_CHARS} chars]"


def tool_ls(folder: str = "") -> str:
    path = safe_path(folder)
    result = subprocess.run(
        ["ls", str(path)],
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT,
    )
    if result.returncode != 0:
        return f"ls error: {result.stderr.strip()}"
    names = result.stdout.splitlines()
    text = cut("\n".join(names[:MAX_LS_ENTRIES]))
    if len(names) > MAX_LS_ENTRIES:
        text += f"\n... and {len(names) - MAX_LS_ENTRIES} more ({len(names)} total)"
    return text


def tool_read_file(name: str, start: int = 1) -> str:
    path = safe_path(name)
    if not path.is_file():
        return f"read_file error: no such file: {name}"
    lines = path.read_text(encoding="utf-8").splitlines()
    first = max(start, 1) - 1
    chunk = lines[first:first + MAX_READ_LINES]
    if not chunk:
        return f"read_file: {name} has only {len(lines)} lines"
    text = cut("\n".join(chunk))
    last = first + len(chunk)
    if last < len(lines):
        text += f"\n... [lines {first + 1}-{last} of {len(lines)}; call read_file with start={last + 1} for more]"
    return text

def window(body: str, pattern: str) -> str:
    if len(body) <= 2 * WINDOW:
        return body
    try:
        match = re.search(pattern, body, re.IGNORECASE)
    except re.error:
        match = None
    if match is None:
        return body[:2 * WINDOW] + " ..."
    start = max(match.start() - WINDOW, 0)
    end = min(match.start() + WINDOW, len(body))
    prefix = "... " if start > 0 else ""
    suffix = " ..." if end < len(body) else ""
    return prefix + body[start:end] + suffix

def tool_grep(pattern: str, start: int = 1) -> str:
    result = subprocess.run(
        ["grep", "-r", "-i", "-E", "-e", pattern, "."],
        cwd=DATA_DIR,
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT,
    )
    if result.returncode == 1:
        return f"grep: no matches for {pattern!r}"
    if result.returncode != 0:
        return f"grep error: {result.stderr.strip()}"
    lines = result.stdout.splitlines()
    files = {line.split(":", 1)[0] for line in lines}
    first = max(start, 1) - 1
    chunk = lines[first:first + MAX_MATCHES]
    if not chunk:
        return f"grep: only {len(lines)} matching lines for {pattern!r}"
    shown = []
    for line in chunk:
        file, text = line.split(":", 1)
        file = file.removeprefix("./")
        id_match = re.match(r"(\[\d+\]) ?(.*)", text)
        if id_match:
            label = id_match.group(1)
            body = id_match.group(2)
            shown.append(f"{file} {label} {window(body, pattern)}")
        else:
            shown.append(f"{file} {window(text, pattern)}")
    last = first + len(chunk)
    header = f"{len(lines)} matching lines in {len(files)} files; showing {first + 1}-{last}"
    if last < len(lines):
        header += f"; call grep with start={last + 1} for more, or use a narrower pattern"
    return cut(header + "\n" + "\n".join(shown))

TOOLS = [
    {
        "name": "ls",
        "description": (
            "List files in the archive folder. The folder is flat, so this mostly shows "
            "story ids; prefer grep to find content."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Subfolder, empty for the root."},
            },
        },
    },
    {
        "name": "read_file",
        "description": (
            f"Read a thread file: header and comments, up to {MAX_READ_LINES} lines per call. "
            "Use start to continue reading a long thread."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "File name, e.g. 50280131.txt"},
                "start": {"type": "integer", "description": "Line to start from, default 1."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "grep",
        "description": (
            "Search all thread files for a case-insensitive extended regular expression "
            "(use | for alternatives). Returns a summary and matching lines as "
            f"'file [comment_id] snippet', {MAX_MATCHES} per page; use start for the next page."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regular expression, e.g. qwen|qwq"},
                "start": {"type": "integer", "description": "Match to start from, default 1."},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "search_comments",
        "description": (
            "Search all comments by meaning (vector search + reranker), not by exact words: "
            "finds comments that discuss the idea even when they use different words. "
            "Returns the top 10 as 'file [comment_id] score=... snippet', most relevant first. "
            "Score is 0-1; below about 0.3 is usually off-topic."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A plain-language question or statement."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "submit",
        "description": (
            "Finish the search and submit relevant comment ids, most relevant first. "
            "An empty list means the archive has no answer."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "comment_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Comment ids from square brackets, most relevant first.",
                },
            },
            "required": ["comment_ids"],
        },
    },
]


SYSTEM_PROMPT = f"""You are a search agent over an archive of Hacker News comments.
Your job: find the comments relevant to the user's question and submit their ids.
You do not write an answer yourself.

Archive layout:
- One flat folder with 844 files, one file per Hacker News story, named <story_id>.txt.
- Each file starts with "# Title: ..." and "# Date: ...", then an empty line.
- Then one comment per line, in time order: "[comment_id] comment text".

How to search:
- grep matches text, not meaning. Try different word roots, synonyms, spellings,
  abbreviations and related names, e.g. "price|pricing|cost|expensive".
- A match on a "# Title:" line means the whole thread is about that topic: consider reading it.
- grep shows short snippets. If a snippet is not enough to judge relevance, use read_file.
- If grep finds more matches than one page, page with start or narrow the pattern.

How to finish:
- Call submit with the ids of relevant comments, most relevant first. Aim for about 10 ids
  when the archive has that many relevant comments; never more than 20.
- Use only the numbers in square brackets, never file names.
- If nothing in the archive answers the question, submit an empty list.
- You have at most {MAX_STEPS} tool calls."""

def run_tool(name: str, args: dict) -> str:
    if name == "ls":
        return tool_ls(args.get("folder", ""))
    if name == "read_file":
        return tool_read_file(args["name"], args.get("start", 1))
    if name == "grep":
        return tool_grep(args["pattern"], args.get("start", 1))
    if name == "search_comments":
        return search_comments(args["query"])
    return f"unknown tool: {name}"

load_dotenv(".env")
client = anthropic.Anthropic()
langfuse = get_client()


def log_step(record: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def agent_loop(question: str, query_id: str | None = None) -> list[int]:
    messages = [{"role": "user", "content": question}]
    for step in range(1, MAX_STEPS + 1):
        started = time.perf_counter()
        with langfuse.start_as_current_observation(
            as_type="span",
            name=f"llm step {step}",
        ) as llm_span:
            response = client.messages.create(
                model=MODEL,
                max_tokens=1024,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
            )
            llm_span.update(
                input=messages[-1]["content"],
                output=[block.model_dump() for block in response.content],
            )
        llm_seconds = time.perf_counter() - started
        messages.append({"role": "assistant", "content": response.content})
        record = {
            "query_id": query_id,
            "question": question,
            "step": step,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "llm_seconds": round(llm_seconds, 2),
            "calls": [],
        }
        calls = [block for block in response.content if block.type == "tool_use"]
        if not calls:
            record["stop"] = "text"
            log_step(record)
            print(f"step {step}: text answer without submit")
            return []
        results = []
        for call in calls:
            if call.name == "submit":
                ids = list(dict.fromkeys(call.input.get("comment_ids", [])))
                invalid = [i for i in ids if i not in COMMENT_IDS]
                if invalid:
                    output = (
                        f"submit rejected: {invalid} are not comment ids, they look like thread "
                        "file names. Submit only numbers from square brackets [comment_id]. "
                        "To pick comments from a thread, read it with read_file. "
                        "Nothing was submitted; call submit again."
                    )
                    record["calls"].append({"tool": "submit_rejected", "args": call.input, "invalid": len(invalid)})
                    print(f"step {step}: submit rejected, {len(invalid)} invalid ids")
                    results.append({
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": output,
                        "is_error": True,
                    })
                    continue
                ids = ids[:MAX_SUBMIT]
                record["calls"].append({"tool": "submit", "args": call.input})
                record["stop"] = "submit"
                log_step(record)
                print(f"step {step}: submit {len(ids)} ids")
                return ids
            started = time.perf_counter()
            with langfuse.start_as_current_observation(as_type="tool", name=call.name) as tool_span:
                try:
                    output = run_tool(call.name, call.input)
                except Exception as error:
                    output = f"tool error: {error}"
                tool_span.update(input=call.input, output=output)
            record["calls"].append({
                "tool": call.name,
                "args": call.input,
                "output_chars": len(output),
                "seconds": round(time.perf_counter() - started, 2),
            })
            print(f"step {step}: {call.name} {call.input} -> {len(output)} chars")
            results.append({
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": output,
            })
        log_step(record)
        messages.append({"role": "user", "content": results})
    log_step({"query_id": query_id, "question": question, "step": MAX_STEPS, "stop": "step_limit"})
    print(f"step limit {MAX_STEPS} reached without submit")
    return []

def run_agent(question: str, query_id: str | None = None) -> list[int]:
    with langfuse.start_as_current_observation(as_type="agent", name="grep-agent") as agent_span:
        agent_span.update(input=question, metadata={"query_id": query_id})
        ids = agent_loop(question, query_id)
        agent_span.update(output=ids)
    langfuse.flush()
    return ids

if __name__ == "__main__":
    ids = run_agent(sys.argv[1])
    print("result:", ids)