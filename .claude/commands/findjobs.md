---
description: Search job boards for roles that fit Darrian's experience, review the best ones, and hand picks to /apply
argument-hint: (optional) "show seen" to include jobs from earlier searches
---

Find jobs worth applying to. $ARGUMENTS

Use Git Bash style commands. Python is `python` (3.12); if that hits the Windows Store alias, use
`C:/Users/darri/AppData/Local/Programs/Python/Python312/python.exe`. Run everything from the repo root.
Never commit anything in `Data/`.

1. **Search.** Run `python job_finder/find_jobs.py search --no-open` (add `--show-seen` if the user asked
   to include jobs from earlier searches). It reads the company boards in `job_finder/companies.toml`,
   Science and Nature Careers, Zintellect, and USAJobs and Adzuna when their keys are set, then writes
   `Data/Job_Matches/matches_<date>.xlsx` and a `.json` file with the same name holding every job's full text.
   If it says USAJobs or Adzuna were skipped, tell the user once that `python job_finder/find_jobs.py keys`
   adds the free keys.

2. **Review the top jobs yourself.** Open the newest `Data/Job_Matches/matches_*.json`. Read the full
   description of the top 8 Strong jobs and the top 6 Long shots. Check each against the CV
   (`python generator/jobgen.py sources` prints it). The score is keyword-based, so use judgment:
   - Say in one line why each one fits, and name the real gaps (years asked for, skills missing).
   - For Zintellect fellowships, give the application deadline (first line of the description) and any
     citizenship or degree-date limit.
   - Flag any that the score got wrong, such as a senior role that slipped through, a non-US job,
     or a wet-lab role the keywords made look computational.
   - Never invent experience the CV does not have.
   Show the list with the `#` number, title, company, location, work type, salary and link.

3. **Hand off.** When the user picks a job number, run
   `python job_finder/find_jobs.py pick <number> --keep-summary`.
   - If the job came from Adzuna, Science Careers or Nature Careers, the file only has a summary.
     Try to fetch the posting from its link. If that works, save the full text to a temporary file and
     run `pick <number> --text-file <file>` instead. If the site blocks it, ask the user to paste the posting.
   - Then continue with the `/apply` steps on the saved `Data/Job_Descriptions/...txt` file.

4. To widen the search, `python job_finder/find_jobs.py add-company "<name>"` adds a company's board.
   Scoring words and weights live in `job_finder/profile.toml`, and filters in `job_finder/settings.toml`.
