import csv
from collections import defaultdict
from config import DATA, CHUNKS

THREADS = DATA / "threads"
POSTS = DATA / "posts.csv"


def one_line(text):
    return " ".join(text.split())


def load_post_dates():
    dates = {}
    with open(POSTS, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            dates[row["story_id"]] = row["published"][:10]
    return dates


def load_threads():
    threads = defaultdict(list)
    with open(CHUNKS, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            threads[row["story_id"]].append(row)
    return threads


def write_thread(story_id, rows, post_date):
    rows.sort(key=lambda r: r["published"])
    date = post_date or rows[0]["published"][:10]
    lines = [f"# Title: {one_line(rows[0]['title'])}", f"# Date: {date}", ""]
    for r in rows:
        lines.append(f"[{r['chunk_id']}] {one_line(r['text'])}")
    path = THREADS / f"{story_id}.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    THREADS.mkdir(parents=True, exist_ok=True)
    post_dates = load_post_dates()
    threads = load_threads()
    missing = 0
    for story_id, rows in threads.items():
        if story_id not in post_dates:
            missing += 1
        write_thread(story_id, rows, post_dates.get(story_id))
    print(f"threads: {len(threads)}")
    print(f"comments: {sum(len(r) for r in threads.values())}")
    print(f"no post date, used first comment: {missing}")
    print(f"folder: {THREADS}")


if __name__ == "__main__":
    main()