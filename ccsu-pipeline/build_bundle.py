"""Build a portable source ZIP using an explicit public-file allowlist.

Installed runtimes, caches, browser profiles and publisher sessions are excluded.
Optionally include one approved dated example for integration testing.
"""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import zipfile

from ccsu_pipeline.common import IST,digest,read_json
from ccsu_pipeline.handoff import export_handoff,read_handoff
from ccsu_pipeline.selection import load_policy

ROOT=Path(__file__).resolve().parent
PUBLIC_ROOT_FILES=[
    '.gitignore','.env.example','START-HERE.md','WHATSAPP-INTEGRATION.md','README.md','COLLAGE.md',
    'DAILY-RUNBOOK.md','ARTICLE-BOUNDARIES.md','JANWANI-DIAGNOSIS.md','POSITIVE-SELECTION.md',
    'SELECTION-POLICY.md','VALIDATION.md','config.json','collage-config.json',
    'selection-policy.json','editorial-preferences.json','package.json','package-lock.json',
    'requirements.txt','run.cmd','setup.cmd','setup.ps1','amarujala_session.py',
    'publisher_login.py','build_bundle.py','validation.json','verification.json',
    
    'COMPONENT-WORKFLOW.md','requirements-layout.txt','config.ubuntu.example.json','collage-config.ubuntu.example.json']
PRIVATE_PARTS={'.auth','.cache','.venv','node_modules','__pycache__','runs','history'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT.parent/'ccsu-pipeline.zip')
    parser.add_argument('--example-date',help='Include one complete approved dated example')
    parser.add_argument('--example-pdf',type=Path,help='Optional already verified PDF of that same example')
    args=parser.parse_args();files={}
    def add(path,name):
        path=Path(path);parts=Path(name).parts
        if any(p=='.env' or (p.startswith('.env.') and p!='.env.example') for p in parts):
            raise ValueError('Private environment files cannot be packaged')
        if not path.is_file() or Path(name).is_absolute() or '..' in parts or set(parts)&PRIVATE_PARTS:
            raise ValueError('Not a public package file: '+name)
        files['ccsu-pipeline/'+name]=path
    for name in PUBLIC_ROOT_FILES:add(ROOT/name,name)
    for path in (ROOT/'ccsu_pipeline').rglob('*'):
        if path.is_file() and path.suffix in ('.py','.cjs') and '__pycache__' not in path.parts:
            add(path,path.relative_to(ROOT).as_posix())
    for path in ROOT.glob('test_*.py'):add(path,path.name)
    for path in (ROOT/'assets').rglob('*'):
        if path.is_file() and path.suffix.lower() in ('.png','.pdf','.svg','.json'):
            add(path,path.relative_to(ROOT).as_posix())
    add(ROOT/'examples/whatsapp_integration.py','examples/whatsapp_integration.py')
    generated={}
    if args.example_date:
        datetime.strptime(args.example_date,'%Y-%m-%d')
        cfg=read_json(ROOT/'config.json');out=(ROOT/cfg['output']).resolve()/args.example_date
        policy=load_policy((ROOT/cfg.get('selection_policy','selection-policy.json')).resolve())
        handoff_path,handoff=export_handoff(out,policy,ROOT/'collage-config.json')
        image,_=read_handoff(handoff_path,args.example_date)
        prefix='example-output/'+args.example_date+'/'
        add(handoff_path,prefix+'handoff.json');add(image,prefix+'collage.png')
        ready=read_json(out/'ready-clips.json');selection=[]
        for clip in ready['clips']:
            path=(out/clip['image_file']).resolve()
            if not path.is_relative_to((out/'selected').resolve()) or digest(path)!=clip['image_sha256']:
                raise ValueError('Selected example changed')
            add(path,prefix+'selected/'+path.name)
            selection.append({k:clip[k] for k in ('id','publication','headline','image_sha256','selection_review')})
        generated['ccsu-pipeline/'+prefix+'selection-summary.json']=json.dumps(
            {'date':args.example_date,'selection_policy':handoff['selection_policy'],
             'sentiment_counts':handoff['sentiment_counts'],'articles':selection},ensure_ascii=False,indent=2).encode('utf-8')
        if args.example_pdf:add(args.example_pdf.resolve(),prefix+'collage.pdf')
    elif args.example_pdf:parser.error('--example-pdf requires --example-date')
    inventory={name:{'bytes':path.stat().st_size,'sha256':digest(path)} for name,path in sorted(files.items())}
    inventory.update({name:{'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in generated.items()})
    manifest={'schema_version':1,'created_at':datetime.now(IST).isoformat(),
        'private_sessions_included':False,'installed_dependencies_included':False,
        'codex_editorial_and_visual_review_required':False,'sender_included':False,
        'api_workflow_requires_key_and_live_validation':True,
        'default_review_mode':'agent','optional_component_mapping_and_api_collage_review_included':True,
        'live_autonomous_workflow_validated':False,
        'optional_api_editorial_reviewer_included':True,'api_reviewer_live_validated':False,
        'example_date':args.example_date,'files':inventory}
    destination=args.output.resolve();destination.parent.mkdir(parents=True,exist_ok=True)
    temp=destination.with_suffix('.zip.tmp')
    with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
        for name,path in sorted(files.items()):z.write(path,name)
        for name,data in sorted(generated.items()):z.writestr(name,data)
        z.writestr('ccsu-pipeline/BUNDLE-MANIFEST.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    with zipfile.ZipFile(temp) as z:
        if z.testzip() is not None:raise ValueError('ZIP integrity check failed')
        for name,item in inventory.items():
            if hashlib.sha256(z.read(name)).hexdigest()!=item['sha256']:raise ValueError('Packaged file checksum mismatch')
    temp.replace(destination)
    print(json.dumps({'zip':str(destination),'files':len(inventory)+1,'bytes':destination.stat().st_size,
        'sha256':digest(destination),'private_sessions_included':False,'example_date':args.example_date}))


if __name__=='__main__':main()
