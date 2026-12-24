# Roblox Niche Finder

Takes a snapshot of Roblox's charts about once an hour and turns the history into niche scores, breakout alerts and 7-day forecasts. Free, no server, no Roblox login.

## Set up (about 10 minutes, on a PC)

1. Unzip the download.
2. On github.com, make a new repository. Choose **Public**: that is what makes the hourly runs and the web page free.
3. On the new repository's page, choose **uploading an existing file**. Open the unzipped folder, select everything inside it, drag it in, then press **Commit changes**.
4. Check that the repository shows a `.github` folder. If it doesn't (Macs hide it), choose **Add file > Create new file**, name it `.github/workflows/track.yml`, and paste in the contents of that file from the zip. On a Mac, Cmd+Shift+. shows hidden files.
5. Go to **Settings > Pages** and set **Source** to **GitHub Actions**.
6. Go to **Actions > Track Roblox > Run workflow**. It takes roughly 5 to 10 minutes.
7. Open `https://YOUR-NAME.github.io/YOUR-REPO/` on your phone and add it to your home screen.

Everything in a public repository, including your keywords and watchlist, can be seen by others.

## Make it yours

- `watch.txt`: links to your own game and rivals.
- `keywords.txt`: ideas to size up. Two are refreshed per run, because Roblox limits searches.
- Alert thresholds are at the top of `tracker.py`.

Alerts are posted to an issue called "Breakout alerts". GitHub notifies you by email or in its app if you watch the repository.

## What works when

| Data collected | What you get |
|---|---|
| First run | Top games, niche scores, new hits, search sizes |
| 1 day | Surge alerts, visits per day, average visit length |
| 2 days | Growth in niche scores |
| 5 full days | First forecasts, weak |
| 7 days | Track record of past breakouts |
| 14 full days | Forecasts that know weekends from weekdays |

## How the numbers work

- **Niche score (0-100):** the average of four rankings against niches of the same type: players in the typical game, how little the biggest game dominates, how many players are in games under 120 days old, and growth in share of players. Niches with under 8 games are pulled toward 50.
- **Niche growth:** measured as a share of the 400 busiest games, so weekends and holidays, which lift everything, don't look like trends.
- **Money tab:** uses Roblox's own Top Earning chart. It shows which games are on it, never how much they make.
- **Track record:** every flagged game is checked again 7 days later, wins and losses both.
- **Surge:** compared with the same time yesterday, minus the platform-wide change.
- **Average visit:** estimated from average players and visits gained. It is not a Roblox figure.
- **Forecast:** two methods are tested on your own past data, and the one that missed by less is used. "Usually off by" is that miss.

## Limits

- It sees games that reach Roblox's charts or your searches. Games that failed are invisible, so every niche looks easier than it is.
- It can't see anyone's revenue or retention. Roblox doesn't publish them.
- Forecasts extend existing patterns. They can't foresee a viral video or a new idea.
- The chart addresses are public but not officially supported, so Roblox can change them.

## If it stops

- **Red X in Actions:** open the run and read the last lines. One-off failures fix themselves on the next run.
- **Gaps in data:** GitHub sometimes starts scheduled runs late or skips them, especially on new accounts. The tool copes with gaps.
- **Schedule switched off:** GitHub does this to repositories with no activity for 60 days. Press **Enable workflow** in Actions.
