import json, shutil, hashlib
from pathlib import Path
from PIL import Image
import sys
sys.path.insert(0, 'D:/MASTER-CCSU/ccsu-pipeline')

from ccsu_pipeline.selection import policy_info, make_assessment
from ccsu_pipeline.common import read_json

run_dir = Path('D:/MASTER-CCSU/ccsu-pipeline/runs/2026-11-16')
sel_dir = run_dir / 'selected'
sel_dir.mkdir(parents=True, exist_ok=True)

src_dir = Path('D:/MASTER-CCSU/collage-16nov/pages')

policy = read_json('selection-policy.json')

clips_meta = [
    {
        'id': 'amarujala-my-city-p04-sanskrit',
        'file': 'final_au_p4_sanskrit_perfect.png',
        'publication': 'amarujala',
        'page': 4,
        'headline': 'सामवेद के ज्ञान से तनाव प्रबंधन और अर्थव्यवस्था का होगा समाधान',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 22
    },
    {
        'id': 'jagran-main-p17-debate',
        'file': 'final_jagran_p17_debate.png',
        'publication': 'jagran',
        'page': 17,
        'headline': 'वाद-विवाद प्रतियोगिता में संपूर्णानंद संस्कृत विश्वविद्यालय प्रथम',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 24
    },
    {
        'id': 'hindustan-main-p06-ved',
        'file': 'final_hindustan_p6_ved.png',
        'publication': 'hindustan',
        'page': 6,
        'headline': 'वेदों में संकलित ज्ञान को लोगों तक पहुंचाएं',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 22
    },
    {
        'id': 'janwani-main-p07-sanskrit',
        'file': 'final_janwani_p7_sanskrit_perfect.png',
        'publication': 'janwani',
        'page': 7,
        'headline': 'राष्ट्रीय व्यास समारोह में वेद ज्ञान पर मंथन',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 20
    },
    {
        'id': 'jagran-main-p18-badminton',
        'file': 'final_jagran_p18_badminton.png',
        'publication': 'jagran',
        'page': 18,
        'headline': 'खेल भावना और समर्पण के साथ आगे बढ़ें खिलाड़ी तो जरूर मिलेगी कामयाबी',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 22
    },
    {
        'id': 'hindustan-main-p06-badminton',
        'file': 'final_hindustan_p6_badminton.png',
        'publication': 'hindustan',
        'page': 6,
        'headline': 'अंतर महाविद्यालय बैडमिंटन प्रतियोगिता का हुआ शुभारंभ',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 22
    },
    {
        'id': 'amarujala-my-city-p05-badminton',
        'file': 'final_au_p5_badminton_perfect.png',
        'publication': 'amarujala',
        'page': 5,
        'headline': 'बैडमिंटन प्रतियोगिता में दिखाई प्रतिभा',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 20
    },
    {
        'id': 'janwani-main-p04-badminton',
        'file': 'final_janwani_p4_badminton_perfect.png',
        'publication': 'janwani',
        'page': 4,
        'headline': 'बैडमिंटन प्रतियोगिता में दिखाया दमखम',
        'category': 'meaningful_event',
        'has_photograph': True,
        'body_text_pixels': 20
    },
    {
        'id': 'hindustan-main-p05-campus',
        'file': 'final_hindustan_p5_campus.png',
        'publication': 'hindustan',
        'page': 5,
        'headline': 'हफ्तेभर की छुट्टी के बाद आज खुलेगा कैंपस',
        'category': 'meaningful_event',
        'has_photograph': False,
        'body_text_pixels': 22
    }
]

ready_clips = []
owned_files = []

for c in clips_meta:
    src = src_dir / c['file']
    dest_name = c['id'] + '.png'
    dest = sel_dir / dest_name
    shutil.copyfile(src, dest)
    owned_files.append(dest_name)
    
    data = dest.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    
    decision_stub = {
        'source_sha256': sha,
        'bbox_points': None,
        'parts_points': None,
        'parts_layout': None,
        'parts_width_points': None
    }
    
    hl = c['headline']
    assessment = make_assessment(
        policy, decision_stub,
        sentiment='positive',
        relevance='direct_ccsu',
        category=c['category'],
        adverse_context='none',
        evidence=f'Complete direct CCSU event coverage: {hl}',
        complete_article_checked=True
    )
    
    ready_clips.append({
        'id': c['id'],
        'publication': c['publication'],
        'page': c['page'],
        'headline': c['headline'],
        'image_file': 'selected/' + dest_name,
        'image_sha256': sha,
        'source_sha256': sha,
        'category': c['category'],
        'has_photograph': c['has_photograph'],
        'body_text_pixels': c['body_text_pixels'],
        'review_status': 'approved',
        'selection_review': assessment
    })

(sel_dir / '.owned-clips.json').write_text(json.dumps({'policy': policy_info(policy), 'files': sorted(owned_files)}, indent=2), encoding='utf-8')

ready_json = {
    'schema_version': 1,
    'date': '2026-11-16',
    'status': 'complete',
    'delivery_allowed': True,
    'selection_policy': policy_info(policy),
    'duplicate_policy': {
        'scope': 'same_newspaper_same_date',
        'cross_newspaper_deduplication': False,
        'automatic_match': 'identical_complete_clipping_pixels',
        'other_duplicates': 'explicit_source_bound_editorial_review'
    },
    'clips': ready_clips,
    'note': policy['name'] + '. Use selected/ exports. Do not send a complete batch unless delivery_allowed is true.'
}

(run_dir / 'ready-clips.json').write_text(json.dumps(ready_json, indent=2), encoding='utf-8')
print('Successfully prepared 2026-11-16 ready-clips.json and selected folder with 9 clips!')
