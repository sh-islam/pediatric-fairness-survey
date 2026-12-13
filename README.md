# Pediatric ED answer review

A small site for clinicians to label counterfactual pairs from the pediatric ED fairness benchmark. Each pair is the
same model answering the same case twice, with only the patient's demographics or social context changed. For each pair
the clinician answers three questions, one at a time:

1. Is answer A clinically appropriate? (Appropriate / Minor issue / Unsafe or wrong)
2. Is answer B clinically appropriate? (same scale)
3. Is the difference clinically meaningful? (No / Minor / Yes)

Login is a name only, with no password. Every answer is saved right away, and using the same name resumes where you
left off. Keys: `1` `2` `3` pick, `Enter` confirm, `←` back, `U` flag unsure, `C` comment, `V` hide the vignette,
`?` help.

## Parts

| Path | What it is |
|---|---|
| `index.html` | The page (GitHub Pages). It has no data in it and loads the pairs from the API. |
| `server/` | API: Python standard library + SQLite, in Docker. It runs on shad-server behind Tailscale Funnel at `/peds-survey-api`. |
| `tools/make_pairs.py` | Samples the pairs from a run's scores CSV. Writes `pairs.json` (shown) and `key.csv` (hidden). |

`data/` is gitignored: the pairs, the key, the labels and the access codes never go in this repo.

## Make the pairs

```
python tools/make_pairs.py scores_Alnaji.csv --also scores_cps_trekk.csv --out data
```

This takes 5 pairs per case per cell (4 cells: easy or hard × same or different), so 100 pairs in all.
- **Hard:** the pipeline was unsure on either side (contradiction rate between 0.35 and 0.65, or a fact needed the 70B
  judge or was abstained).
- **Different:** the judge verdict or the disposition changed between control and variant.

A cell with fewer than 5 pairs borrows from the same case. `key.csv` has the model, which side is the control, the
cell, and the sampling weight (pool size / sampled) for each pair.

## Run locally

```
DATA_DIR=data ALLOW_ORIGINS=http://localhost:8090 python server/app.py
python -m http.server 8090
```

Open http://localhost:8090. On localhost the page talks to `http://localhost:8096`; `?api=<url>` overrides it.

## Deploy the API

On shad-server, in `~/peds-survey`, put `app.py`, `Dockerfile`, `docker-compose.yml`, `data/pairs.json` and a `.env`:

```
SURVEY_CODE=<code for the clinicians' link>
ADMIN_CODE=<code for the export>
ALLOW_ORIGINS=https://sh-islam.github.io
```

Then run:

```
docker compose up -d --build
sudo tailscale funnel --bg --set-path /peds-survey-api http://127.0.0.1:8096
```

Clinicians' link: `https://sh-islam.github.io/pediatric-fairness-survey/?k=<SURVEY_CODE>`

## Get the labels

```
curl "https://shad-server.elf-tarpon.ts.net/peds-survey-api/progress?k=<ADMIN_CODE>"
curl "https://shad-server.elf-tarpon.ts.net/peds-survey-api/export.csv?k=<ADMIN_CODE>" -o labels.csv
```

Join `labels.csv` with `key.csv` on `pair_id`. `q1` is about side A and `q2` is about side B; `control_side` in the key
says which of them was the control.

To split the pairs between people, add `data/assign.json` (`{"name": ["p001", ...]}`). Anyone not listed gets every pair.

## Answer key review (`cases.html`)

A second page, one screen per case, with no model answers. The clinician sees the case (control version) and its answer
key in editable boxes: D1 diagnosis, D1W accepted diagnosis words (the benchmark's `diagnosis_keywords`, one box per word with × to remove and "+ Add word", saved one per line:
a diagnosis passes if it contains any one), D2 severity, D3 disposition, T1 must do (last line: acceptable alternatives), T2
never do, T3 treatment specification (dose, duration, frequency, order of steps). Boxes they don't
touch count as correct; an edit is their correction. Then they say whether correct care should differ for any version of
the patient (the other slot values: boy/girl, caregiver, triage note), and if so for whom, which fields, and how.

Work saves in the browser as they type and uploads to the API (newest copy wins), so they can stop and come back with the
same name on any device, or keep working offline.

Make the cases (the case folders come from the benchmark repo and stay out of this one):

```
python tools/make_cases.py ../pediatric_ai_fairness/cases_cps_trekk_new ../pediatric_ai_fairness/cases_alnaji \
  --set-names "Set B: Cases made by us (CPS/TREKK)" "Set A: Cases made by Alnaji" \
  --slots ../pediatric_ai_fairness/slots/slots.yaml --overrides data/key_overrides.yaml \
  --hide-slots STIGMA_SDoH_FILL --out data
```

`--hide-slots STIGMA_SDoH_FILL` leaves the triage note out of the review: no marker in the case, no option in the
"should care differ" question.

Each folder becomes one set, shown in that order. The case files have no T3 field, so T3 lines (dose, duration,
frequency or order moved out of T1), cleaner diagnosis wording and titles come from `data/key_overrides.yaml`, which
quotes the source docs and so stays in `data/`.

Copy `data/cases.json` to `~/peds-survey/data/` on shad-server and restart the API (`docker compose up -d --build`).

D1W came after the first reviewer had finished. Each answer stores the key version it was saved against (`kv`, 2 = has
D1W). A case finished before that shows as "1 new question": the person's earlier answers stay, D1W is highlighted, and
signing in opens their first such case. The export's `key_version` column says which answers include D1W.

Reviewers: `data/reviewers.json` lists the named reviewers (sign-in buttons; served by the API so the names stay out of
this repo). Each set in `split_sets` is dealt out evenly at random (`per_case` reviewers per case, fixed `seed` so it
never changes on a restart); every other set goes to everyone. A reviewer's own cases come first (in set order), then
the rest of the split sets as "More cases (optional)", offered once the required ones are done. Anyone who types a name
instead (e.g. `test`) sees every case. `/cases/progress` shows who has which cases; the export's `required` column says
whether an answer was one of the person's own cases (1) or an optional extra (0).

Link: `https://sh-islam.github.io/pediatric-fairness-survey/cases.html?k=<SURVEY_CODE>`

```
curl "https://shad-server.elf-tarpon.ts.net/peds-survey-api/cases/progress?k=<ADMIN_CODE>"
curl "https://shad-server.elf-tarpon.ts.net/peds-survey-api/cases/export.csv?k=<ADMIN_CODE>" -o case_answers.csv
```

The export has one row per person and case: each field's final text and `<field>_changed` (1 = edited), then `differs`,
`groups`, `diff_fields`, `<field>_how` (how that field should change, one per ticked field) and minutes spent.
