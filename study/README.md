# How good are the AI forecasters? Instructions for running the study

Thank you for doing this. You will ask Claude forecasters for about 1,000 sets of forecasts of past weather, on your own computer and your
own Claude account, then grade them against what really happened, against a newer government forecast, and against ordinary trained code, and send back a report. You don't need to know anything about weather or code.
Everything is in this repository; most of the work is starting a command and leaving it to run.

**What you send back at the end:** two files, `report.md` and `study-results.zip`.

**The one rule that matters:** nobody looks at what the weather did until every forecast is locked. The program enforces it. Please don't look any of it up, and don't
change anything in the `study` folder, except where a step says so. If something goes wrong, write down what happened: it goes in the report.

## What you need
- A computer you can leave on for some days: a Mac with macOS 15 or newer, a Windows 10 or 11 PC, or Linux. It can sleep; the study just waits.
- A paid Claude plan. The study reads roughly 40 million tokens and writes roughly 2 million (an estimate; step 5 measures yours). A Max plan is the
  comfortable choice. On a Pro plan it may take a few weeks. Step 5 shows you what it takes out of *your* plan before you commit.
- No API key of any kind, for Claude or for weather data. If this computer has a Claude API key set up, the study ignores it, so it can't be charged.
- 2 GB of free disk.

## Step 1. Get the three tools (10 minutes)
Open a terminal: on a Mac, press Cmd+Space, type `Terminal`, press Enter. On Windows, open the Start menu, type `PowerShell`, press Enter.

1. **Claude Code**, which asks the forecasters. Skip this if typing `claude --version` prints a number.
   - Mac or Linux: `curl -fsSL https://claude.ai/install.sh | bash`
   - Windows: `irm https://claude.ai/install.ps1 | iex`
2. **uv**, which runs the study's program.
   - Mac or Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - Windows: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
3. **Git**, which downloads the repository. Type `git --version`. If a Mac offers to install the developer tools, accept. On Windows, install it from https://git-scm.com/downloads/win.

Close the terminal and open a new one, so that it finds them.

## Step 2. Sign in, and make sure it can't cost extra (5 minutes)
1. Type `claude` and press Enter. Follow the browser prompts and sign in with your Claude plan, not with an API key. Then type `/exit`.
2. On https://claude.ai, open **Settings**, then **Usage**, and find **Usage credits** (also called extra usage). If it is on, the study could keep going past your plan's limit
   and charge you for it. Turn it off, or set the monthly limit to an amount you are happy with. With it off, the study simply waits when you reach your limit.

## Step 3. Download the study (5 minutes)
Copy these lines one at a time. The address in the first is this repository's own: on its GitHub page, the green **Code** button shows it.

```
git clone THE-ADDRESS
cd bluebird-public
```

Don't download or update the repository again until you have finished: every forecast has to come from the same version.
Whenever you open a new terminal later, type `cd bluebird-public` first.

## Step 4. Check that everything is ready (5 minutes)
```
uv run --frozen study/study.py check
```
The first time, this also downloads Python and the few libraries the study needs, in a place of their own. Every line should say `ok`, and the last one `Ready.` It checks, among other things, that the forecasters have no way to look anything up. If a line says `FIX`, it says what to do.

## Step 5. Try five pages, and see what they cost you (about half an hour)
1. Type `claude`, then `/usage`. Write down the two percentages: the current session and the week. Type `/exit`.
2. Run `uv run --frozen study/study.py forecast --pages 5`
3. Look at `/usage` again.

Those five pages are 20 answers and one small memory check, and they count: they are part of the study. The whole study is about 50 times as much.
If that is more than you want to give, tell the person who sent you this before you go on. A shorter run still counts, because the pages come in random order. Decide by your time and your allowance only, never by results.

## Step 6. Ask the forecasters (days, on its own)
```
uv run --frozen study/study.py forecast
```

- **On a Mac**, put `caffeinate -i` in front so the computer stays awake: `caffeinate -i uv run --frozen study/study.py forecast`
- **At your usage limit** it waits and tries again every 20 minutes. Leave it running.
- **To stop**, press Ctrl+C once and give it a few minutes to finish the answers it is waiting for. The same command goes on where it stopped. Nothing is lost, also if the computer restarts.
- **To use your plan for something else**, stop it, or ask for a few pages at a time: `forecast --pages 30`.
- **To go faster**, add `--at-once 6`. **If other work feels slow**, use `--at-once 1`.
- **To see how far it is**, open a second terminal: `uv run --frozen study/study.py status`

Each page holds five airports on one morning and is asked four times: by two Claude models, on a page with only numbers and on the same page with what people wrote that morning.

## Step 7. Lock the answers, then find out what happened (about half an hour)
Only when you have finished asking. After the lock, no forecast can be added.

```
uv run --frozen study/study.py lock
uv run --frozen study/study.py outcomes
```

The first prints a lock code: keep it. If you stopped before every page was done, it says so, and tells you what to type to lock what you have. If the second says some airports are left, run it again.

## Step 8. Work out the results and have Claude write the report (about an hour)
```
uv run --frozen study/study.py results
```
It takes a few minutes and prints the main answers at the end.

Then, in the `bluebird-public` folder, type `claude`, and paste this whole message:

> You are writing the report of a forecasting study that has just been run on this computer. Read study/README.md, study/PLAN.md, study/REPORT.md, study/settings.yaml and study/grade.py first, then study/data/results.md in full.
> The study asks whether forecasters add anything to trained code. Either answer is useful, so lean toward neither. Write study/data/report.md exactly as study/REPORT.md asks. Copy every number from results.md. Don't soften a bad result or dress up an unclear one, and never write "can't tell" as "the same". Say which results are verdicts and which are clues.
> You may run your own analysis in study/data/work to explain something (`study/data/rows.jsonl` has every question with every number and the outcome; run your own programs with `uv run --no-project --python 3.13 --with numpy python FILE`), but mark it in the report as looked at afterwards. Ask me for anything only I know, such as dates, my plan, and what went wrong on the way.
> Don't change anything in the study folder outside study/data, and don't ask for any new forecasts.

It will ask your permission to run commands; say yes to the ones above and to its own analysis in `study/data/work`.

## Step 9. Have a second Claude check it (half an hour)
Close that session with `/exit`, type `claude` again for a fresh one, and paste:

> You are an independent checker. Someone else ran a forecasting study here and wrote study/data/report.md. Read study/PLAN.md, then the report. Don't trust the report or study/grade.py.
> 1. Write your own short program in study/data/check that works from study/data/answers, study/data/keys, study/data/table and study/data/airports, and recomputes all six main questions with their ranges. The trained code's numbers are in the keys ("old" for step b, "default" for step c), and so is the list of hard questions ("hard"). Run it with `uv run --no-project --python 3.13 --with numpy python FILE`.
> 2. Check that each forecaster's answer was read fairly: a change without an allowed reason must count as no change, and an answer that failed or was marked "remembered" must be left out for everyone it is compared with.
> 3. Pick ten graded questions at random and check by hand, from the airport's own reports, what happened, paying attention to time zones. Pick five pages at random and look for anything on them that could only be known after 6:15 AM Eastern that day.
> 4. Check that every number in the report is in study/data/results.md, that clues are not called verdicts, and that every departure from the plan is admitted.
> Write what you found to study/data/check.md: what matches, what doesn't, and what you would change in the report. Don't edit the report.

Then open the first session again with `claude --resume`, pick it from the list, and tell it: "Read study/data/check.md. Fix what is wrong in the report, and add what the check found to section 8."

Read the report yourself. Anything you can't follow, ask Claude to say more plainly.

## Step 10. Send it back (5 minutes)
```
uv run --frozen study/study.py pack
```
It names two files in the `study/data` folder: `report.md` and `study-results.zip`. Send both to the person who gave you these instructions, the same way they reached you. The zip holds the forecasts,
the outcomes, the tables and the token counts. It also holds your report (with your plan and computer), any error messages Claude Code gave, and the names of
any files you changed in this folder. It holds no password or sign-in. Look through it before you send it.

## If something goes wrong
- **"claude is not installed, or this window can't find it":** open a new terminal. If that doesn't help, run the install line of step 1 again and read what it says about your PATH.
- **It stops and talks about signing in:** type `claude`, sign in, `/exit`, and run the same command again.
- **A model "did not answer" in the check:** your plan may not include it, or it may be busy. Try again later. If it never works, tell the person who sent you this before you start.
- **Many answers fail** (more than about 1 in 20): stop, and ask Claude in the folder to read one of the failed files in `study/data/answers`.
- **Anything else:** open `claude` in the folder and describe it. Don't let it change the program. If the program must be changed, tell the person who sent you this first.

---

The sealed pages (`pages.tar.xz`) were made by `pull.py`, `figures.py` and `page.py` from public archives: NOAA's models, the National Blend and Weather Service bulletins, airport reports from the Iowa Environmental
Mesonet, the University of Utah's HRRR archive, and ECMWF open data (© ECMWF, CC BY 4.0, reduced to the values at 60 airports). You don't need to make them again.
