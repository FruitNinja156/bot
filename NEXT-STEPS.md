# Next steps

Planning notes for the next round of work on the bot. Nothing here is built yet.

Status as of 14 Dec 2026: branch `recaps-and-reports` (local, not pushed) has the automatic recap
posting, the monthly/quarterly/mid-year/annual PDF reports and the hardening fixes. **Do item 1
before that branch goes live**; the rest can follow in any order.

Suggested order: 1 → 2 → 3 → 4, then merge.

---

## 1. Telegram only, for now (X and LinkedIn on hold) — DONE

**Why first:** as written, the branch posts recaps and reports to *every platform that has
secrets set*, and the closing post already uses `--send all`. If the LinkedIn or X secrets are
still in the repo, they would start receiving images and PDFs as soon as the branch is merged.

**Change:**
- Closing post in `.github/workflows/esx-post.yml`: `--send all` → `--send telegram`.
- `RECAP_TARGETS` / `REPORT_TARGETS`: default to `telegram` instead of `all`
  (`publish.targets_from_env`).
- Keep the LinkedIn/X code in place, so turning them back on later is a setting, not a rewrite.
  (Optionally delete the LinkedIn/X secrets meanwhile; the bot skips any platform without secrets.)

**Size:** a few lines. Tests need a small update.

---

## 2. Keep generated data out of the public repo — DONE 14 Dec 2026 (private FruitNinja156/bot-data; history scrubbed)

**What's generated today:** `data/prices.csv` (the price history), `.esx_post_state.json`,
`data/published.json`, and everything in `reports/` (images, captions, PDFs). All of it is
committed to the public repo after each run.

**Caveat: a branch can't be private on its own.** On GitHub, visibility is set per repository,
so every branch of a public repo is public. The two workable options:

| Option | How it works | Pros | Cons |
|---|---|---|---|
| **A. Separate private data repo** (recommended) | New private repo, e.g. `bot-data`. The workflow checks out the code from `bot` and the data from `bot-data`, and pushes results only to `bot-data`. Pushing needs a fine-grained token limited to `bot-data` with Contents: write, stored as a secret. | Code stays public (shareable, free Actions minutes); data is private; the code repo's history stops growing hourly. | One extra secret; slightly more workflow setup. |
| **B. Make `bot` itself private** | Flip the repository to private. Nothing else changes. | Simplest. | Code is no longer public. Private repos use the account's free Actions minutes (2,000/month on the Free plan; current usage is roughly 250–500 min/month, so likely fine, but check the plan's current limits before relying on it). |

Not suitable: Actions *artifacts* (deleted after at most 90 days, so no long-term history);
*releases* (public in a public repo).

**Existing history:** the prices and images already committed stay in the public repo's git
history even after moving. Removing them needs a history rewrite (`git filter-repo`) and a force
push. They may already have been cloned, so treat them as public either way. Decide whether
that's worth doing.

**Also:** the workflow comment about "commits count as repo activity" applies to GitHub's own
scheduler, which isn't used (cron-job.org starts the runs). Moving commits elsewhere is safe.

**To decide:** A or B? With A, the new repo's name.

---

## 3. Treasury bills: their own track — recap images DONE (equities only + T-bill line); text posts, movement alerts and report page still to do

**What the data shows:** five T-bills are on the ticker (`TBL28D270107`, `TBL91D270311`,
`TBL182D270610`, `TBL364D261224`, `TBL364D271209`). Four have sat at ETB 1,000.00 since they
appeared. `TBL364D261224` shows ETB 4,860.00, with a −2.8% change reported once (28 Oct) and none
since. It matures on 24 Dec 2026 and should then drop off the ticker. Today they are mixed in with
equities in the text posts and the daily/weekly recaps. That inflates the "unchanged" counts (7
flat on 11 Dec, 5 of them T-bills) and crowds the weekly chart. The PDF reports already separate
them.

**Proposal:**
1. **Remove T-bills from the equity posts and recaps.** Use `market.kind()` (already written) in
   `esx_bot._stocks` and `recap.is_stock`, like `IBMM`. Replace them with one compact line, e.g.
   `🏛️ T-bills: 5 listed · no price changes`.
2. **Post a separate T-bill update only when something happens:**
   - a T-bill's price or reported change differs from the last one posted;
   - a new T-bill appears (new auction listed);
   - a T-bill leaves the ticker (matured).

   Keep the last-posted T-bill snapshot in the state file, as already done for equities. Check
   once a day at the close run, not hourly, so a burst of tiny moves can't flood the channel.
3. **Template:** tenor, maturity date, days to maturity, price, change since last post. A small
   table image if more than one moved.
4. **Reports:** keep the "Government securities" page, and add days-to-maturity and a
   maturity timeline (which bills mature in the next 30/90 days).
5. **Yields: not yet.** A yield needs ESX's price convention (is 1,000 the face value? What does
   4,860 mean?). Confirm that from ESX documentation before showing any yield, or it will be wrong.

**To decide:** daily check at close (proposed) or immediately on the hourly runs?

---

## 4. Report and recap redesign — DONE (recap images; report carousel + A4 print PDF). Hourly text posts still to review

**Goal:** easier to read and more informative, on a phone (Telegram readers) as well as printed.
**Start the implementation by loading the `dataviz` skill**, and the `pdf` skill for the PDF
work, and follow them. The principles below are the brief.

**Numbers instead of percentages on line charts (your request):**
- Plot prices in **ETB** and the index in **points**. Show the % change as a label (in the
  chart title or at the line's end), not as the axis.
- Caveat: prices range from about ETB 400 (TELE) to about ETB 2,300 (AWAB). On one shared axis the
  cheaper stocks become flat lines. So use **one small chart per stock, each with its own ETB
  axis** (small multiples). The recap's single "intraday path" chart becomes a grid of mini-charts
  in ETB.
- The index stays in points (it starts at 100 and reads like a number, e.g. 101.12).

**Readability principles:**
- **Each page title is the takeaway**, e.g. "Banks lifted the index 1.1% in November", not
  "Market index & breadth". The written summary already has these sentences; reuse them.
- **One message per chart, one or two charts per page.** Drop charts that don't earn their place
  on a thin market. The correlation matrix is the first candidate (with few trades it's mostly
  noise and hard for a general audience); replace it with a simple "days each stock actually
  traded" chart.
- **Label directly** on lines and bars (no legends). Every ticker keeps **the same colour in every
  chart**.
- **Colour only for meaning:** green up, red down, grey for everything else. Always pair colour
  with ▲/▼ or +/− so it works for colour-blind readers and in black-and-white print.
- **Tables:** right-aligned numbers, units in the header (ETB, %), fewer columns. Consider
  splitting the 10-column performance table into "Price" and "Risk" tables. Add a sparkline
  column.
- **Show start and end values** on every line chart, so readers get exact numbers without
  reading the axis.
- **Typography and grid:** two or three text sizes, consistent margins, nothing under 8 pt,
  enough white space that pages don't feel packed.
- **Key-numbers box on page 1:** index level and change, best and worst stock, interbank rate,
  T-bill line.
- **Check on a phone:** view each page at phone width before shipping. Decide whether the PDF
  stays A4 portrait (good for printing) or moves to a phone-friendlier page shape.
- **Recap images** get the same treatment: ETB mini-charts, T-bills out (item 3), consistent
  colours.

**To decide:** A4 portrait or phone-first pages? Calendar quarters and years (current), or the
Ethiopian fiscal year (Hamle–Sene)?

---

## Open decisions

1. Data storage: separate private repo (A) or make `bot` private (B)?
2. Remove the old prices and images from the public history, or leave them?
3. T-bill alerts: once a day at close, or hourly?
4. Report pages: A4 portrait or phone-first?
5. Periods: calendar or Ethiopian fiscal year?
