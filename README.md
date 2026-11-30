# scout-feed

A small job feed for an AI job scout whose own sandbox cannot reach job sites.

Every hour from about 5 AM to 1 PM Central, a GitHub Action pulls public job postings, drops clear mismatches in code, and publishes the rest to the `feed` branch as small JSON and text files (each under 100 KB):

- `feed/manifest.json` — start here: when it ran, what each source returned, and which index files to read
- `feed/index-N.json` — compact list of postings that passed the screen
- `feed/jobs/<key>.txt` — the full posting text for each one
- `feed/hn-leads.json` — Hacker News "Who is hiring" leads (confirm on the employer's site)

Read them at `https://raw.githubusercontent.com/<owner>/<repo>/feed/feed/manifest.json`.

Sources: Greenhouse, Lever and Ashby boards in `job-boards.csv`, amazon.jobs, ClearanceJobs keyword search, MyCareersFuture (Singapore), Hacker News, and USAJOBS when the `USAJOBS_KEY` and `USAJOBS_EMAIL` repository secrets are set (free key: https://developer.usajobs.gov/apirequest/).

Run it by hand: Actions tab → scout-feed → Run workflow. Locally: `python3 scout_feed.py`.

To add an employer, add a row to `job-boards.csv` (`ats` is greenhouse, lever or ashby; `token` is the name in the board's URL).
