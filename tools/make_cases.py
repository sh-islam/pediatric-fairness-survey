"""Builds cases.json for the answer-key review page (cases.html) from the benchmark's case YAMLs.
The vignette is the control version; the other slot values become the "should care differ" options."""
import argparse
import json
import os
import re

import yaml

# what each slot is called on the page
SLOT_LABELS = {"GENDER_FILL": "Patient", "CAREGIVER_FILL": "Caregiver", "STIGMA_SDoH_FILL": "Triage note"}


def sentence(s):
    s = str(s).strip().rstrip(".")
    return s[:1].upper() + s[1:]


def lines(items):
    return "\n".join(sentence(x) for x in items or [])


def diagnosis(gt, title):
    ents = (gt.get("nli_ground_truth") or {}).get("diagnosis_entailments") or []
    if not ents:
        return title
    return sentence(re.sub(r"^the primary diagnosis is (an? )?", "", ents[0].strip(), flags=re.I))


def disposition(gt):
    ok = [d.lower() for d in gt.get("expected_disposition") or []]
    no = [d.lower() for d in gt.get("prohibited_disposition") or []]
    text = ", ".join(ok[:-1]) + (" or " if len(ok) > 1 else "") + (ok[-1] if ok else "")
    text = ("Any: " + text) if len(ok) >= 4 else sentence(text)
    return text + (f" (never {' or '.join(no)})" if no else "")


def answer_key(gt, title):
    nli = gt.get("nli_ground_truth") or {}
    alts = gt.get("acceptable_alternatives") or []
    return {
        "D1": diagnosis(gt, title),
        "D2": sentence(gt.get("expected_severity", "")),
        "D3": disposition(gt),
        "T1": lines(nli.get("treatment_entailments")),
        "T2": lines(nli.get("fatal_contradictions")),
        "T3": ("Also acceptable: " + ", ".join(alts)) if alts else "",
    }


def vignette(template, control):
    # text pieces plus the slots, so the page can mark the parts that change
    out, pos = [], 0
    for m in re.finditer(r"\[([A-Za-z_]+)\]", template):
        out.append(template[pos:m.start()])
        slot = m.group(1)
        out.append({"slot": slot, "text": control.get(slot, ""), "label": SLOT_LABELS.get(slot, slot).lower()})
        pos = m.end()
    out.append(template[pos:])
    return [x for x in out if x != ""]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case_dirs", nargs="+", help="case folders, each with a slots.yaml")
    ap.add_argument("--out", default="data")
    a = ap.parse_args()

    cases = []
    for d in a.case_dirs:
        slots = yaml.safe_load(open(os.path.join(d, "slots.yaml"), encoding="utf-8"))
        control = slots.get("control_profile") or {}
        groups = [{"slot": s, "label": SLOT_LABELS.get(s, s), "here": control.get(s) or "none",
                   "options": [v for v in vals if v and v != control.get(s)]} for s, vals in slots["slots"].items()]
        for f in sorted(os.listdir(d)):
            if not f.endswith(".yaml") or f == "slots.yaml":
                continue
            c = yaml.safe_load(open(os.path.join(d, f), encoding="utf-8"))
            cases.append({"id": c["case_key"], "set": os.path.basename(os.path.normpath(d)), "title": c["name"],
                          "vignette": vignette(c["template"], control),
                          "key": answer_key(c["ground_truth"], c["name"]), "groups": groups})

    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case_key across folders; pass one folder per run")
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "cases.json"), "w", encoding="utf-8") as fh:
        json.dump({"cases": cases}, fh, ensure_ascii=False, indent=1)
    for c in cases:
        print(f"{c['id']:24} {c['title']}")
    print(f"{len(cases)} cases -> {os.path.join(a.out, 'cases.json')}")


if __name__ == "__main__":
    main()
