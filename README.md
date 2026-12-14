# BirrN ESX bot

Posts Ethiopian Securities Exchange (ESX) prices to Telegram, LinkedIn and X, builds daily and
weekly recap images, and publishes monthly / quarterly / mid-year / annual PDF market reports.
Everything runs on GitHub Actions, triggered by cron-job.org.

## What goes out, and when (Addis Ababa time)

| Time | cron-job.org `mode` | What happens |
|---|---|---|
| 9:00 AM | `snapshot` | 🌅 Pre-opening post (Telegram). On Mondays, last week's recap if Friday's run missed it. A **PDF report** if one is due (see below). |
| 9:35 AM | `hourly` | 🔔 Opening post, only if prices changed |
| 10 AM – 3 PM | `hourly` | ⏱️ Hourly posts, only if prices changed |
| 3:45 PM | `close` | 🏁 Closing post (Telegram; LinkedIn and X are on hold), then the **daily recap image**, plus the **weekly recap image** on Fridays |

No new cron-job.org jobs are needed: recaps and reports ride on the existing `snapshot` and `close` runs.

**Look** – 1080×1350 images in BirrN midnight navy with guilloche ornaments, set in Inter, with QR codes to the Telegram channel and LinkedIn page; suitable for re-posting on LinkedIn. Equities only: the interbank rate and T-bills get one summary line.

**Daily recap** – posted after the closing post. Skipped (but still saved) on a holiday, i.e. when
the day's prices are identical to the previous close.

**Weekly recap** – posted on Friday after the daily one. If Friday's run failed, Monday's 9:00 run posts it.

**Reports** (`reports.py`) come in two formats:
- **Carousel** – 7 midnight slides (1080×1350): cover, at a glance, index, top movers, price board,
  rates & T-bills, and a closing slide with QR codes. Posted to Telegram as one album; also saved as
  `<period>-carousel.pdf`, which LinkedIn shows as a swipeable document post.
- **Print PDF** – 10 A4 pages with a navy guilloche cover and white pages: summary, index & breadth,
  equity performance (with closing ranges), price paths, risk, activity & returns, rates & T-bills,
  longer-term view, methodology + disclaimer. Every page headline states its finding.

Captions are built when posting; no caption files are saved.

| Report | Covers | Goes out |
|---|---|---|
| Monthly | calendar month | first 9:00 AM run after the month ends |
| Quarterly | Jan–Mar, Apr–Jun, Jul–Sep, Oct–Dec | next morning after the monthly |
| Mid-year | Jan–Jun (H2 = Jul–Dec) | next morning after the quarterly |
| Annual | calendar year | next morning after the half-year |

One report per morning, so at year end December, Q4, H2 and the annual report go out on four
consecutive mornings. A report is skipped if fewer than 60% of the period's weekdays have data
(this is why H2 2026 and the 2026 annual report won't go out automatically: recording started on
23 Sep 2026). You can still build or post any period with the **report** button.

Where things are posted:

| | Telegram | LinkedIn | X |
|---|---|---|---|
| Recap image | photo + caption | image post | image + short caption |
| Report | slide album + the print PDF | carousel PDF as a document post | cover slide + short caption |

Everything posted is recorded in `data/published.json`, so a re-run or retry never posts the same
item twice to the same platform.

## Running things by hand

GitHub → **Actions → ESX price post → Run workflow**:

- `recap`: rebuild today's recap images. Tick **publish** to post them too.
- `report`: build a PDF report. Put `2026-11`, `2026-Q4`, `2026-H1` or `2026` in **period**
  (empty = whatever is due today). Tick **publish** to post it. The files appear in `reports/`.

On your own computer:

```powershell
pip install -r requirements.txt
python esx_bot.py                          # print current prices (posts nothing)
python recap.py --daily --weekly           # build today's recap images into reports/
python reports.py --period 2026-11         # build the November 2026 report into reports/monthly/
python reports.py --list-due               # which report would go out today, and why (not)
python -m pytest -q tests                  # offline tests, post nothing
```

## Settings

**Where the data lives.** This public repository holds code only. Price history, state files (`.esx_post_state.json`, `data/published.json`), recap images and reports are kept in the private repository **FruitNinja156/bot-data**, which the workflow checks out into `./store` and pushes back to. It needs the secret `DATA_REPO_TOKEN`: a fine-grained token limited to `bot-data` with *Contents: Read and write*. When the token expires the bot stops with a clear error; create a new one and update the secret. (Variable `DATA_REPO` can point to a different data repo.) Locally, set `BIRRN_DATA_DIR` to a checkout of `bot-data`, otherwise files are read and written in this folder (ignored by git).

**Secrets** (Settings → Secrets and variables → Actions → *Secrets*): `DATA_REPO_TOKEN`, `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_CHAT_ID`, `LINKEDIN_ACCESS_TOKEN` (expires every 60 days), optional `LINKEDIN_AUTHOR_URN`,
and the four X keys `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`.
A platform without its secrets is simply skipped.

**Variables** (same page, *Variables* tab), all optional:

| Variable | Default | Example |
|---|---|---|
| `RECAP_TARGETS` | `telegram` (LinkedIn and X on hold) | `telegram linkedin`, or `all` |
| `REPORT_TARGETS` | `telegram` | `telegram linkedin`, or `all` |
| `REPORTS_AUTOPUBLISH` | `true` | `false` = build due reports without posting, so you can review the PDF first, then post it with the `report` button + publish |

## Exit codes (in the Actions log)

`0` OK · `1` esx.et served an unexpected page (retried on a fresh server, debug snapshot saved) ·
`3` esx.et unreachable (retried) · `4` prices saved but a platform refused the post, e.g. an
expired LinkedIn token (not retried, so nothing is posted twice).

## Files

| File | What it does |
|---|---|
| `esx_bot.py` | fetches the ticker, appends to `data/prices.csv` (in the data repo), posts text updates |
| `market.py` | reads the price history; classifies equities / T-bills / rates |
| `recap.py` | daily and weekly recap images ("ESX Daily Close", "ESX Week in Review") |
| `design.py` | the midnight look: colours, guilloche ornaments, Inter typeface, Telegram/LinkedIn QR codes (links set at the top) |
| `assets/fonts/` | Inter typeface (SIL Open Font Licence, see `OFL-LICENSE.txt`) |
| `analytics.py` | period statistics (index, returns, volatility, drawdown, breadth, correlation) |
| `reports.py` | report carousel slides, print PDF, "what's due" logic |
| `publish.py` | image/PDF posting to Telegram, LinkedIn, X, with double-post protection |
| `tests/` | offline tests (run automatically on GitHub when code changes) |

All analytics are descriptive. Reports and recaps carry "informational only, not investment advice".
