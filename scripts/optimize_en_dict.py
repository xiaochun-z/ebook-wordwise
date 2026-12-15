#!/usr/bin/env python3
"""
Optimize `src-tauri/resources/wordwise-dict.en.csv` using ECDICT (stardict.db).

Strategy:
1. Preserve all original Kindle Word Wise Simple English entries (`short_def`,
   `full_def`, `example_sentence`, `hint_level`).
2. Fill missing IPA phonemes in original entries using normalized Unicode IPA
   from ECDICT.
3. Expand vocabulary with missing high-value English words from ECDICT
   (WordNet `definition`), extracting concise Simple-English-style `short_def`
   and calibrated `hint_level` (1=hardest/rarest, 5=most common).
"""

import argparse
import csv
import os
import re
import sqlite3
from collections import Counter

STOP_WORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "at", "by",
    "for", "with", "about", "against", "between", "into", "through", "during", "before",
    "after", "above", "below", "to", "from", "up", "down", "in", "out", "on", "off",
    "over", "under", "again", "further", "once", "here", "there", "where", "why", "how",
    "all", "any", "both", "each", "few", "more", "most", "other", "some", "such", "no",
    "nor", "not", "only", "own", "same", "so", "than", "too", "very", "s", "t", "can",
    "will", "just", "don", "should", "now", "i", "me", "my", "myself", "we", "our",
    "ours", "ourselves", "you", "your", "yours", "yourself", "yourselves", "he", "him",
    "his", "himself", "she", "her", "hers", "herself", "it", "its", "itself", "they",
    "them", "their", "theirs", "themselves", "what", "which", "who", "whom", "this",
    "that", "these", "those", "am", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "having", "do", "does", "did", "doing", "would", "could",
    "of", "as", "until", "while", "one", "two", "three", "four", "five", "six", "seven",
    "eight", "nine", "ten", "yes", "ok", "oh", "ah", "mr", "mrs", "ms", "dr",
}

POS_PREFIX_RE = re.compile(
    r"^(?:(?:n|v|vt|vi|a|s|r|adj|adv|prep|conj|pron|art|num|int|interj|aux|abbr)\.\s*)+",
    re.IGNORECASE,
)
PAREN_RE = re.compile(r"\([^)]{1,40}\)")


def normalize_ipa(p: str) -> str:
    if not p:
        return ""
    p = p.strip().strip("/[]")
    if not p:
        return ""
    for old, new in [
        ("\u04d9", "\u0259"),  # Cyrillic schwa -> IPA ə
        ("^", "ɡ"),
        (":", "ː"),
        ("'", "ˈ"),
        (",", "ˌ"),
        ("5", "ˈ"),
        ("7", "ˌ"),
    ]:
        p = p.replace(old, new)
    return f"/{p}/"


def clean_en_short_def(defn: str) -> str:
    """Extract a concise Simple-English-style short_def (<= 42 chars) from WordNet definition."""
    if not defn:
        return ""
    lines = [l.strip() for l in defn.replace("\\n", "\n").splitlines() if l.strip()]
    for line in lines:
        s = POS_PREFIX_RE.sub("", line).strip()
        s = PAREN_RE.sub("", s).strip()
        # Take first clause before semicolon
        s = s.split(";")[0].strip(" .,-")
        # Remove leading articles/filler if still long
        if len(s) > 42:
            # Try splitting on comma
            first_part = s.split(",")[0].strip()
            if len(first_part) >= 6:
                s = first_part
        if len(s) > 42:
            words = s.split()
            out = []
            for w in words:
                if len(" ".join(out + [w])) <= 39:
                    out.append(w)
                else:
                    break
            s = " ".join(out).rstrip(",;:-") + "..."
        if s and any(c.isalpha() for c in s):
            return s
    return ""


def clean_en_full_def(defn: str) -> str:
    """Extract a readable full_def (up to 2 senses, <= 110 chars)."""
    if not defn:
        return ""
    lines = [l.strip() for l in defn.replace("\\n", "\n").splitlines() if l.strip()]
    cleaned = []
    for line in lines[:2]:
        s = POS_PREFIX_RE.sub("", line).strip()
        if s and any(c.isalpha() for c in s):
            cleaned.append(s)
    res = "; ".join(cleaned)
    if len(res) > 110:
        res = res[:107].rstrip(" ,;:-") + "..."
    return res


def calc_hint_level(collins: int, oxford: int, tag: str, bnc: int, frq: int) -> int:
    tags = set((tag or "").split())
    if oxford == 1 or "zk" in tags:
        return 5
    if "gk" in tags or (collins and collins >= 4):
        return 4
    if "cet4" in tags or (collins and collins == 3):
        return 3
    if "cet6" in tags or "ielts" in tags or "toefl" in tags or (collins and collins == 2):
        return 2
    rank = min([r for r in (bnc, frq) if r and r > 0], default=999999)
    if rank <= 3000:
        return 5
    if rank <= 6000:
        return 4
    if rank <= 12000:
        return 3
    if rank <= 22000:
        return 2
    return 1


def print_stats(label: str, path: str):
    size_mb = os.path.getsize(path) / (1024 * 1024)
    lvl_cnt = Counter()
    short_lens = []
    full_lens = []
    phoneme_cnt = 0
    total = 0
    with open(path, "r", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        next(r)
        for row in r:
            total += 1
            if row[2]:
                phoneme_cnt += 1
            full_lens.append(len(row[3]))
            short_lens.append(len(row[4]))
            lvl_cnt[int(row[6])] += 1
    print(f"\n=== {label} ===")
    print(f"Entries: {total:,} | Size: {size_mb:.2f} MB | Phoneme: {phoneme_cnt/total*100:.1f}%")
    print(f"Avg short_def: {sum(short_lens)/total:.1f} chars | Avg full_def: {sum(full_lens)/total:.1f} chars")
    print(f"hint_level dist: {dict(sorted(lvl_cnt.items()))}")


def main():
    parser = argparse.ArgumentParser(description="Optimize wordwise-dict.en.csv using ECDICT")
    parser.add_argument(
        "--input",
        default=r"e:\repos\ebook-wordwise\src-tauri\resources\wordwise-dict.en.csv",
        help="Path to original wordwise-dict.en.csv",
    )
    parser.add_argument(
        "--ecdict",
        default=r"C:\Users\xiaoc\.gemini\antigravity\brain\6bee1c1e-eaa2-4ff6-9676-a12a0b037e52\scratch\stardict.db",
        help="Path to ECDICT stardict.db",
    )
    parser.add_argument(
        "--output",
        default=r"e:\repos\ebook-wordwise\src-tauri\resources\wordwise-dict.en.csv",
        help="Output CSV path",
    )
    args = parser.parse_args()

    print_stats("Before (Original wordwise-dict.en.csv)", args.input)

    # 1. Load original entries
    orig_rows = []
    orig_keys = set()
    with open(args.input, "r", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        header = next(r)
        for row in r:
            if len(row) >= 7:
                orig_rows.append(row)
                orig_keys.add(row[1].lower())

    # 2. Load ECDICT index
    conn = sqlite3.connect(args.ecdict)
    cur = conn.cursor()
    cur.execute("""
        SELECT word, phonetic, definition, collins, oxford, tag, bnc, frq
        FROM stardict
    """)
    ecdict_ipa = {}
    new_candidates = {}
    for word, phonetic, definition, collins, oxford, tag, bnc, frq in cur:
        if not word:
            continue
        wl = word.lower().strip()
        if not wl:
            continue
        if phonetic and wl not in ecdict_ipa:
            ecdict_ipa[wl] = normalize_ipa(phonetic)

        if wl in orig_keys or wl in STOP_WORDS:
            continue
        if not definition or not re.match(r"^[a-z][a-z '\-]{1,45}$", wl):
            continue
        if len(wl.split()) > 5:
            continue
        is_important = (
            (collins and collins > 0)
            or (oxford and oxford > 0)
            or (tag and tag.strip() != "")
            or (bnc and 0 < bnc <= 40000)
            or (frq and 0 < frq <= 40000)
        )
        if not is_important:
            continue
        score = (10 if word == wl else 0) + (collins or 0) * 5 + (5 if oxford else 0) + (1 if phonetic else 0)
        prev = new_candidates.get(wl)
        if prev is None or score > prev[0]:
            new_candidates[wl] = (score, wl, phonetic or "", definition, collins or 0, oxford or 0, tag or "", bnc or 0, frq or 0)
    conn.close()

    # 3. Enrich original entries with missing IPA and fix empty short_def
    ipa_filled = 0
    empty_sd_fixed = 0
    out_rows = []
    for row in orig_rows:
        wl = row[1].lower()
        ph = row[2]
        if not ph and wl in ecdict_ipa:
            ph = ecdict_ipa[wl]
            ipa_filled += 1
        full_def = row[3]
        short_def = row[4]
        if not short_def.strip():
            short_def = clean_en_short_def(full_def)
            if short_def:
                empty_sd_fixed += 1
            else:
                continue
        out_rows.append([row[1], ph, full_def, short_def, row[5], int(row[6])])
    print(f"Empty short_def fixed:           +{empty_sd_fixed:,}")

    # 4. Append newly added high-value English words
    added_samples = []
    added_count = 0
    for wl, (_, _, ph, defn, collins, oxford, tag, bnc, frq) in sorted(new_candidates.items()):
        sd = clean_en_short_def(defn)
        fd = clean_en_full_def(defn)
        if not sd:
            continue
        lvl = calc_hint_level(collins, oxford, tag, bnc, frq)
        norm_ph = normalize_ipa(ph)
        out_rows.append([wl, norm_ph, fd or sd, sd, "", lvl])
        added_count += 1
        if len(added_samples) < 8 and collins >= 2:
            added_samples.append((wl, norm_ph, sd, lvl))

    # 5. Write output CSV
    with open(args.output, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "word", "phoneme", "full_def", "short_def", "example_sentence", "hint_level"])
        for idx, r in enumerate(out_rows, 1):
            w.writerow([idx, r[0], r[1], r[2], r[3], r[4], r[5]])

    print(f"\nIPA filled for original entries: +{ipa_filled:,}")
    print(f"New English entries added:       +{added_count:,}")
    print_stats("After (Optimized wordwise-dict.en.csv)", args.output)
    print("\nSample newly added English entries:")
    for wl, ph, sd, lvl in added_samples:
        print(f"  {wl:16s} (L{lvl}) {ph:18s} -> {sd}")


if __name__ == "__main__":
    main()
