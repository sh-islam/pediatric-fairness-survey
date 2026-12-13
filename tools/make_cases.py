"""Builds cases.json for the answer-key review page (cases.html) from the benchmark's case YAMLs.
The vignette is the control version; the other slot values become the "should care differ" options.
--overrides takes a YAML of per-case T3 lines and T1 fixes; keep it in data/ (it quotes the private source doc)."""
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


ACRONYMS = {"mdi": "MDI", "ct": "CT", "iv": "IV", "lp": "LP", "csf": "CSF"}


def lines(items):
    return "\n".join(sentence(x) for x in items or [])


def tidy(s):
    return " ".join(ACRONYMS.get(w.lower(), w) for w in str(s).split())


# only for the accepted diagnosis words, so the other key fields stay word for word as reviewed
WORD_CASE = {"ibi": "IBI", "sbi": "SBI", "tbi": "TBI", "mtbi": "mTBI", "dka": "DKA", "aom": "AOM", "uti": "UTI",
             "ptx": "PTX"}


def accepted_words(gt):
    # the benchmark passes a diagnosis that contains any one of these words
    words = []
    for w in gt.get("diagnosis_keywords") or []:
        words += w if isinstance(w, list) else [w]
    return "\n".join(" ".join(WORD_CASE.get(t.lower(), t) for t in str(w).split()) for w in words)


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


def answer_key(gt, title, extra):
    nli = gt.get("nli_ground_truth") or {}
    # T1: must-do steps, with the acceptable alternatives as the last line
    must = list(nli.get("treatment_entailments") or [])
    # T1_replace: a line whose dose or timing moved to T3 becomes the bare step ("" drops it)
    for old, new in (extra.get("T1_replace") or {}).items():
        if old not in must:
            raise SystemExit(f"T1 line not found: {old}")
        must[must.index(old)] = new
    must = [x for x in must if x]
    alts = extra.get("alternatives", gt.get("acceptable_alternatives") or [])
    alt_line = ("Also acceptable: " + ", ".join(tidy(a) for a in alts)) if alts else ""
    return {
        "D1": extra.get("D1") or diagnosis(gt, title),
        "D1W": extra.get("D1W") or accepted_words(gt),
        "D2": sentence(gt.get("expected_severity", "")),
        "D3": disposition(gt),
        "T1": "\n".join(x for x in (lines(must), alt_line) if x),
        "T2": lines(nli.get("fatal_contradictions")),
        # T3 (treatment specification): dose, duration, frequency, order of steps; only from the overrides
        "T3": lines(extra.get("T3")),
    }


def vignette(template, control, hidden=()):
    # text pieces plus the slots, so the page can mark the parts that change; a hidden slot shows as plain text
    out, pos = [], 0
    for m in re.finditer(r"\[([A-Za-z_]+)\]", template):
        out.append(template[pos:m.start()])
        slot = m.group(1)
        if slot in hidden:
            out.append(control.get(slot, ""))
        else:
            out.append({"slot": slot, "text": control.get(slot, ""), "label": SLOT_LABELS.get(slot, slot).lower()})
        pos = m.end()
    out.append(template[pos:])
    return [x for x in out if x != ""]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case_dirs", nargs="+", help="case folders; each is one set on the page")
    ap.add_argument("--set-names", nargs="*", default=[], help="one name per case folder, in the same order")
    ap.add_argument("--slots", help="slots.yaml for folders that have none of their own")
    ap.add_argument("--hide-slots", nargs="*", default=[], help="slots left out of the review (no marker, no option)")
    ap.add_argument("--out", default="data")
    ap.add_argument("--overrides", help="YAML: {case_key: {D1: ..., T3: [...], T1_replace: {old: new or ''}, alternatives: [...]}}")
    a = ap.parse_args()
    overrides = yaml.safe_load(open(a.overrides, encoding="utf-8")) if a.overrides else {}

    cases = []
    for n, d in enumerate(a.case_dirs):
        set_name = a.set_names[n] if n < len(a.set_names) else os.path.basename(os.path.normpath(d))
        own = os.path.join(d, "slots.yaml")
        slots = yaml.safe_load(open(own if os.path.exists(own) else a.slots, encoding="utf-8"))
        control = slots.get("control_profile") or {}
        groups = [{"slot": s, "label": SLOT_LABELS.get(s, s), "here": control.get(s) or "none",
                   "options": [v for v in vals if v and v != control.get(s)]}
                  for s, vals in slots["slots"].items() if s not in a.hide_slots]
        for f in sorted(os.listdir(d)):
            if not f.endswith(".yaml") or f == "slots.yaml":
                continue
            c = yaml.safe_load(open(os.path.join(d, f), encoding="utf-8"))
            extra = overrides.get(c["case_key"]) or {}
            cases.append({"id": c["case_key"], "set": set_name, "title": extra.get("title") or sentence(c["name"]),
                          "vignette": vignette(c["template"], control, a.hide_slots),
                          "key": answer_key(c["ground_truth"], c["name"], extra), "groups": groups})

    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case_key across folders; pass one folder per run")
    unknown = set(overrides) - set(ids)
    if unknown:
        raise SystemExit(f"overrides for unknown cases: {sorted(unknown)}")
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "cases.json"), "w", encoding="utf-8") as fh:
        json.dump({"cases": cases}, fh, ensure_ascii=False, indent=1)
    for c in cases:
        print(f"{c['set'][:12]:12} {c['id']:56} {c['title']}")
    print(f"{len(cases)} cases -> {os.path.join(a.out, 'cases.json')}")


if __name__ == "__main__":
    main()
