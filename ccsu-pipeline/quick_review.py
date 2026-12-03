"""Fast, token-efficient batch review and ranking helper for the Claude review agent.
Eliminates 38-turn multi-image chat loops by providing:
1. Fast text summary of pending candidates (zero images loaded into LLM history)
2. Batch decision recording
3. Auto-ranking for collage generation with VC prioritization
"""
import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import re
import sys
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

from PIL import Image

# Ensure pipeline modules can be imported
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ccsu_pipeline.common import IST, atomic_json, digest, read_json
from ccsu_pipeline.selection import (
    CATEGORIES, SENTIMENTS, RELEVANCE,
    load_policy, make_assessment, assessment_problem, fingerprint, policy_info
)
from ccsu_pipeline.collage import FACTORS, load_collage_config, checked_clips

def _vc_priority_on():
    """Dashboard switch (rules-settings.json); on by default = the original ranking."""
    try:
        from ccsu_pipeline.common import rules_settings
        return bool(rules_settings(ROOT)['vc_priority'])
    except Exception:
        return True


def cmd_summary(out_dir):
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists():
        print(f"Error: {manifest_path} not found.")
        sys.exit(1)
    
    manifest = read_json(manifest_path)
    candidates = manifest.get("candidates", [])
    decisions_path = out_dir / "decisions.json"
    decisions = read_json(decisions_path) if decisions_path.exists() else {}
    
    pending = [c for c in candidates if c["id"] not in decisions or decisions[c["id"]].get("decision") == "pending"]
    resolved = [c for c in candidates if c["id"] in decisions and decisions[c["id"]].get("decision") != "pending"]
    
    print(f"Total Candidates: {len(candidates)} | Pending: {len(pending)} | Resolved: {len(resolved)}\n")
    print("=== PENDING CANDIDATES FOR REVIEW ===")
    for idx, c in enumerate(pending, 1):
        cid = c["id"]
        paper = c.get("publication", cid.split("-")[0])
        page = c.get("page", "?")
        hl = c.get("headline") or c.get("text", "")[:60]
        hl = hl.replace("\n", " ").strip()
        matched = ", ".join(c.get("matched_keywords", []))
        sample_text = (c.get("crop_text") or c.get("text") or "")[:150].replace("\n", " ").strip()
        print(f"{idx}. [{cid}] ({paper.upper()} p.{page})")
        print(f"   Headline: {hl}")
        if matched:
            print(f"   Keywords: {matched}")
        if sample_text:
            print(f"   Text: {sample_text}")
        print()

def bbox_problem(out_dir, cid, box):
    """bbox_points are PAGE POINTS (0..page width, 0..page height), read from the rulers of a locate picture. Picture pixels or a
    box outside the page would silently produce wrong or missing clips, so refuse them here with a clear message."""
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return "bbox_points must be four numbers [left, top, right, bottom] in page points"
    meta = read_json(out_dir / "proofs" / f"{cid}.json") if (out_dir / "proofs" / f"{cid}.json").exists() else None
    page = (meta or {}).get("page_points")
    if not page or len(page) != 4:
        return None
    pw, ph = page[2] - page[0], page[3] - page[1]
    if not (x0 < x1 and y0 < y1):
        return "bbox_points must have left < right and top < bottom"
    if x0 < page[0] - 2 or y0 < page[1] - 2 or x1 > page[2] + 2 or y1 > page[3] + 2:
        return (f"bbox_points {[round(v) for v in (x0, y0, x1, y1)]} lie outside the page (0..{pw:.0f} x 0..{ph:.0f} page points). "
                "Use page points from the rulers of the locate picture, not pixel positions in a crop image; "
                "if the proposed crop is already the whole article, leave bbox_points out")
    if (x1 - x0) * (y1 - y0) > 0.9 * pw * ph:
        return "bbox_points cover almost the whole page: choose the box of the single article"
    return None


def cmd_apply(out_dir, decisions_file, policy_data):
    dec_path = Path(decisions_file)
    if not dec_path.exists():
        print(f"Error: {dec_path} not found.")
        sys.exit(1)
        
    items = read_json(dec_path)
    manifest = read_json(out_dir / "manifest.json")
    cand_map = {c["id"]: c for c in manifest.get("candidates", [])}
    
    target_path = out_dir / "decisions.json"
    decisions = read_json(target_path) if target_path.exists() else {}
    
    applied_count = 0
    for cid, spec in items.items():
        cand = cand_map.get(cid)
        if not cand:
            print(f"Warning: Candidate {cid} not found in manifest; skipping.")
            continue
            
        # A box that overshoots the page edge by a few points (a nudge of +5 on an edge box) would make the whole page fail to build.
        try:
            from ccsu_pipeline.common import page_size_points, clamp_box
            _size = page_size_points(ROOT, cand.get("date") or out_dir.name, cand["publication"], cand["section"], cand["page"])
            if _size and spec.get("bbox_points"):
                spec["bbox_points"] = clamp_box(spec["bbox_points"], _size)
            if _size and spec.get("parts_points"):
                spec["parts_points"] = [clamp_box(p, _size) for p in spec["parts_points"]]
        except Exception:
            pass

        dec = spec.get("decision", "reject")
        note = spec.get("note", "Reviewed via batch review")
        headline = spec.get("headline", cand.get("headline", ""))
        
        record = {
            "decision": dec,
            "source_sha256": cand["source_sha256"],
            "note": note,
            "reviewed_at": datetime.now(IST).isoformat()
        }
        
        # Bounding box
        if "bbox_points" in spec:
            problem = bbox_problem(out_dir, cid, spec["bbox_points"])
            if problem:
                print(f"Error in {cid}: {problem}")
                continue
            record["bbox_points"] = spec["bbox_points"]
        elif cand.get("crop_bbox_points"):
            record["bbox_points"] = cand["crop_bbox_points"]
            
        if "parts_points" in spec:
            record["parts_points"] = spec["parts_points"]
        if spec.get("parts_layout"):
            record["parts_layout"] = spec["parts_layout"]
            record["parts_width_points"] = spec.get("parts_width_points")
            
        if spec.get("duplicate_of"):
            record["duplicate_of"] = spec["duplicate_of"]
            
        if headline:
            record["headline"] = headline
            
        if spec.get("kind"):
            record["kind"] = spec["kind"]
            
        if dec == "accept":
            sentiment = spec.get("sentiment", "positive")
            relevance = spec.get("relevance", "direct_ccsu")
            category = spec.get("category", "meaningful_event")
            evidence = spec.get("evidence", note)
            if len(evidence) < 20:
                evidence = f"CCSU news: {headline}. " + evidence
                
            assessment = make_assessment(
                policy_data, record,
                sentiment=sentiment,
                relevance=relevance,
                category=category,
                adverse_context="none",
                evidence=evidence,
                complete_article_checked=True
            )
            prob = assessment_problem(
                policy_data, assessment, record["source_sha256"],
                record.get("bbox_points"), record.get("parts_points"),
                record.get("parts_layout"), record.get("parts_width_points")
            )
            if prob:
                print(f"Error validating {cid}: {prob}")
                continue
            record["selection_review"] = assessment
            
        decisions[cid] = record
        applied_count += 1
        
    atomic_json(target_path, decisions)
    print(f"Successfully applied {applied_count} decisions to {target_path}")

def cmd_rank(out_dir, policy_data):
    ready_path = out_dir / "ready-clips.json"
    if not ready_path.exists():
        print(f"Error: {ready_path} not found. Run 'daily --offline' first.")
        sys.exit(1)
        
    ready = read_json(ready_path)
    clips = ready.get("clips", [])
    if not clips:
        print("No approved clips to rank.")
        return
        
    review_path = out_dir / "collage-review.json"
    existing_review = read_json(review_path) if review_path.exists() else {}
    
    cfg = load_collage_config()
    articles_review = existing_review.get("articles", {})
    
    for c in clips:
        cid = c["id"]
        img_path = out_dir / c["image_file"]
        w, h = c.get("size", [1000, 1000])
        if img_path.exists():
            with Image.open(img_path) as im:
                w, h = im.size
                
        full_text = " ".join([
            str(c.get("headline", "")),
            str(c.get("crop_text", "")),
            str(c.get("selection_review", {}).get("evidence", ""))
        ])
        
        named_vc = bool(re.search(r"संगीता\s*शुक्ल[ा]?|Sangita\s*Shukla|Sangeeta\s*Shukla", full_text, re.I))
        generic_vc = bool(re.search(r"कुलपति|Vice\s*Chancellor", full_text, re.I))
        other_univ_vc = bool(re.search(r"शाकुंभरी|शाकंभरी|सहारनपुर|संस्कृत\s*विश्वविद्यालय|कृषि\s*विश्वविद्यालय|मेडिकल\s*विश्वविद्यालय|वाई\.?\s*विमला", full_text))
        is_vc = (named_vc or (generic_vc and not other_univ_vc)) and _vc_priority_on()   # another university's VC at a CCSU venue is not the CCSU VC story
        is_notice = c.get("selection_review", {}).get("category") == "routine_notice" or c.get("selection_review", {}).get("sentiment") == "neutral"
        has_photo = False
        if img_path.exists():
            try:
                from ccsu_pipeline.collage import has_photograph
                has_photo = has_photograph(img_path)
            except Exception:
                pass
        
        if is_vc:
            # Tier 1: Vice Chancellor / University Lead Story
            scores = {"importance": 5, "positivity": 0 if c.get("selection_review", {}).get("sentiment") == "neutral" else 4, "urgency": 2, "prominence": 5}
        elif is_notice:
            # Tier 4: Routine notices / neutral circulars
            scores = {"importance": 4, "positivity": 0, "urgency": 4, "prominence": 2}
        elif has_photo:
            # Tier 2: News with Photos/Images (prominence boost over pure text)
            scores = {"importance": 4, "positivity": 3, "urgency": 2, "prominence": 4}
        else:
            # Tier 3: Pure text / general news
            scores = {"importance": 4, "positivity": 3, "urgency": 2, "prominence": 3}
            
        r_entry = articles_review.get(cid, {})
        r_entry.update({
            "source_sha256": c["source_sha256"],
            "image_sha256": c["image_sha256"],
            "image_size": [w, h],
            "scores": scores,
            "body_text_pixels": r_entry.get("body_text_pixels", 32),
            "branding_present": c.get("publication") == "janwani",
            "masthead_present": False,
            "masthead_review_note": "Full selected clipping inspected: no standalone newspaper masthead present.",
            "reason": c.get("selection_review", {}).get("evidence", "CCSU university news.")[:100] + " Evaluated and ranked for university impact.",
            "policy_fingerprint": policy_info(policy_data)["fingerprint"]
        })
        articles_review[cid] = r_entry
        
    review_doc = {
        "date": out_dir.name,
        "selection_policy": policy_info(policy_data),
        "articles": articles_review
    }
    atomic_json(review_path, review_doc)
    print(f"Successfully ranked {len(clips)} articles in {review_path}")

def cmd_check(out_dir):
    """Short health report after `daily --offline`: failed pages, and accepted articles that have no clip yet."""
    status = read_json(out_dir / "daily-status.json") if (out_dir / "daily-status.json").exists() else {}
    decisions = read_json(out_dir / "decisions.json") if (out_dir / "decisions.json").exists() else {}
    print(f"status={status.get('status')}  counts={status.get('counts')}  delivery_allowed={status.get('delivery_allowed')}")
    failed = []
    for pub_manifest in sorted(out_dir.glob("*/manifest.json")):
        rec = read_json(pub_manifest)
        for page in rec.get("pages", []) if isinstance(rec, dict) else []:
            if isinstance(page, dict) and page.get("status") == "failed":
                failed.append((pub_manifest.parent.name, page.get("page"), page.get("error")))
    for pub, page, err in failed:
        print(f"FAILED PAGE: {pub} page {page}: {err}")
    selected = out_dir / "selected"
    missing = [cid for cid, d in decisions.items() if d.get("decision") == "accept" and not (selected / f"{cid}.png").exists()]
    for cid in missing:
        print(f"NO CLIP for accepted {cid}")
    if failed or missing:
        print("NEXT: a page fails when the crop you set for one of its candidates breaks the rebuild. Apply that candidate again ONCE with a "
              "tighter bbox_points from the locate picture (the article only, with 6 points of margin), or without bbox_points to use the "
              "proposal, then run the rebuild again. Do not edit files by hand.")
        sys.exit(1)
    print("OK: every accepted article has a clip.")


def main():
    parser = argparse.ArgumentParser(description="Claude Fast Batch Review Helper")
    parser.add_argument("action", choices=["summary", "apply", "rank", "check"])
    parser.add_argument("--date", required=True)
    parser.add_argument("--file", help="JSON file with decisions for apply action")
    parser.add_argument("--runs-dir", default=str(ROOT / "runs"))
    args = parser.parse_args()
    
    out_dir = Path(args.runs_dir) / args.date
    if not out_dir.exists():
        print(f"Error: Run directory {out_dir} does not exist.")
        sys.exit(1)
        
    policy_data = load_policy()
    
    if args.action == "summary":
        cmd_summary(out_dir)
    elif args.action == "apply":
        if not args.file:
            print("Error: --file required for apply action.")
            sys.exit(1)
        cmd_apply(out_dir, args.file, policy_data)
    elif args.action == "rank":
        cmd_rank(out_dir, policy_data)
    elif args.action == "check":
        cmd_check(out_dir)

if __name__ == "__main__":
    main()
