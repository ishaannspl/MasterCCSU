"""Lossless newspaper crops, including stories with nonrectangular footprints."""
import math

import pymupdf
from PIL import Image

def valid_rect(box,bounds):
    if len(box)!=4 or not all(math.isfinite(v) for v in box):raise ValueError('Invalid crop coordinates')
    rect=pymupdf.Rect(box)
    if not bounds.contains(rect):
        # PDF rectangle intersections use float32, while reviewed JSON uses
        # decimal points. Clamp only round-off smaller than a rendered pixel.
        epsilon=0.0001
        expanded=pymupdf.Rect(bounds.x0-epsilon,bounds.y0-epsilon,bounds.x1+epsilon,bounds.y1+epsilon)
        if expanded.contains(rect):
            rect=pymupdf.Rect(max(rect.x0,bounds.x0),max(rect.y0,bounds.y0),min(rect.x1,bounds.x1),min(rect.y1,bounds.y1))
        else:raise ValueError('Crop part is outside the reviewed bounds')
    if rect.is_empty or rect.width<2 or rect.height<2:
        raise ValueError('Crop part is outside the reviewed bounds')
    return rect

def save_clip(page,source,destination,clip,image_source=False,parts=None,parts_layout=None,parts_width_points=None):
    clip=valid_rect(list(clip),page.rect)
    selected=[valid_rect(p,clip) for p in parts] if parts else [clip]
    if parts_layout not in (None,'source','reading_order'):raise ValueError('Unknown source-part layout')
    if parts_layout=='reading_order':
        if not parts or not isinstance(parts_width_points,(int,float)) or not math.isfinite(parts_width_points) or not 10<=parts_width_points<=page.rect.width:
            raise ValueError('Reading-order parts need a reviewed column width')
        scale=(180 if image_source else 300)/72
        width=round(parts_width_points*scale);panels=[]
        raw=Image.open(source).convert('RGB') if image_source else None
        for part in selected:
            if raw is not None:panel=raw.crop([round(v*scale) for v in part])
            else:
                piece=page.get_pixmap(dpi=300,clip=part,alpha=False)
                panel=Image.frombytes('RGB',(piece.width,piece.height),piece.samples)
            panels.append(panel.resize((width,max(1,round(panel.height*width/panel.width))),Image.Resampling.LANCZOS))
        gap=round(2*scale);canvas=Image.new('RGB',(width,sum(p.height for p in panels)+gap*(len(panels)-1)),'white');top=0
        for panel in panels:canvas.paste(panel,(0,top));top+=panel.height+gap
        canvas.save(destination);return
    if image_source:
        scale=180/72
        origin=[round(v*scale) for v in clip]
        with Image.open(source) as raw:
            original=raw.convert('RGB')
            if not parts:original.crop(origin).save(destination);return
            canvas=Image.new('RGB',(origin[2]-origin[0],origin[3]-origin[1]),'white')
            for part in selected:
                pixels=[round(v*scale) for v in part]
                canvas.paste(original.crop(pixels),(pixels[0]-origin[0],pixels[1]-origin[1]))
    else:
        full=page.get_pixmap(dpi=300,clip=clip,alpha=False)
        if not parts:full.save(destination);return
        canvas=Image.new('RGB',(full.width,full.height),'white')
        for part in selected:
            piece=page.get_pixmap(dpi=300,clip=part,alpha=False)
            canvas.paste(Image.frombytes('RGB',(piece.width,piece.height),piece.samples),
                         (piece.x-full.x,piece.y-full.y))
    canvas.save(destination)
