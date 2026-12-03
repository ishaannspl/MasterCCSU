"""Enlarge reviewed printed headline pixels, retaining the complete source body.

No OCR text or font substitution is used. Word gaps permit line wrapping without
splitting Devanagari characters. The original selected PNG remains unchanged.
"""
from PIL import Image, ImageDraw


def headline_card(source, review):
    w, h = source.size
    if not isinstance(review, dict) or review.get('reviewed') is not True or len(review.get('note', '').strip()) < 20:
        raise ValueError('A complete source-bound headline boundary review is required')
    lines = review.get('lines_pixels', [])
    start = review.get('body_start_y')
    scale = review.get('scale')
    if type(start) is not int or not 0 < start < h or not isinstance(scale, (int, float)) or not 0.35 <= scale <= 3.5:
        raise ValueError('Invalid headline enlargement or body boundary')
    if not lines or any(len(b) != 4 or any(type(v) is not int for v in b) or not (0 <= b[0] < b[2] <= w and 0 <= b[1] < b[3] <= h) for b in lines):
        raise ValueError('Headline rectangle is outside the original selected image')
    for i, a in enumerate(lines):
        for b in lines[i+1:]:
            if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                raise ValueError('Headline source rectangles overlap')
    together=review.get('keep_together_boxes',[])
    for b in together:
        if len(b)!=4 or any(type(v) is not int for v in b) or not any(a[0]<=b[0]<b[2]<=a[2] and a[1]<=b[1]<b[3]<=a[3] for a in lines):
            raise ValueError('A no-break group must lie inside a reviewed source headline')
    # Mask only the reviewed title. Any text outside it must survive in the body.
    body = source.convert('RGB').copy()
    draw = ImageDraw.Draw(body)
    for l, t, r, b in lines:
        draw.rectangle((l, t, r-1, b-1), fill='white')
    prefix=review.get('standfirst');prefix_image=None;prefix_meta=None
    above_body=body.crop((0,0,w,start))
    if prefix is not None:
        box=prefix.get('box_pixels',[]);zoom=prefix.get('scale')
        if prefix.get('reviewed') is not True or len(prefix.get('note','').strip())<20:
            raise ValueError('Review the complete standfirst source block')
        if len(box)!=4 or any(type(v) is not int for v in box) or not (0<=box[0]<box[2]<=w and 0<=box[1]<box[3]<=start):
            raise ValueError('Standfirst rectangle is outside the reviewed prefix')
        if not isinstance(zoom,(int,float)) or not 1<=zoom<=2.5:
            raise ValueError('Invalid standfirst enlargement')
        for a in lines:
            if min(a[2],box[2])>max(a[0],box[0]) and min(a[3],box[3])>max(a[1],box[1]):
                raise ValueError('Standfirst overlaps the original headline')
        small=prefix.get('body_text_pixels');regular=prefix.get('remaining_body_text_pixels')
        if any(not isinstance(v,(int,float)) or not 5<=v<=150 for v in (small,regular)):
            raise ValueError('Review original standfirst and remaining body glyph sizes')
        prefix_image=source.crop(box).convert('RGB')
        prefix_image=prefix_image.resize((round(prefix_image.width*zoom),round(prefix_image.height*zoom)),Image.Resampling.LANCZOS)
        prefix_meta={'source_box_pixels':box,'scale':zoom,'body_text_pixels':min(small*zoom,regular)}
        l,t,r,b=box;ImageDraw.Draw(above_body).rectangle((l,t,r-1,b-1),fill='white')
    residual = above_body.convert('L').point(lambda p: 255 if p < 220 else 0)
    if residual.getbbox():
        raise ValueError('The headline boundary would drop other source text')
    split = review.get('body_split_y')
    splits = review.get('body_split_ys', [split] if split is not None else [])
    if not isinstance(splits,list) or len(splits)>3 or any(type(v) is not int for v in splits) or splits!=sorted(set(splits)):
        raise ValueError('Invalid reviewed body column boundaries')
    source_boxes = [[0, start, w, h]]
    for split in splits:
        if not start+40 < split < h-40:
            raise ValueError('Invalid reviewed body column boundary')
        if min(body.crop((0, split, w, split+1)).convert('L').getdata()) < 200:
            raise ValueError('A body column boundary would split printed text or a photograph')
    edges=[start]+splits+[h]
    source_boxes=[[0,a,w,b] for a,b in zip(edges,edges[1:])]
    column_gap = max(12, round(w*0.035))
    card_width = review.get('card_width_pixels', w) if not splits else w*len(source_boxes)+column_gap*(len(source_boxes)-1)
    if type(card_width) is not int or not w <= card_width <= w*4.2:
        raise ValueError('Invalid reviewed article card width')
    body_canvas = Image.new('RGB', (card_width, max(b[3]-b[1] for b in source_boxes)), 'white')
    body_boxes = []
    for i, box in enumerate(source_boxes):
        x = (card_width-w)//2 if not splits else i*(w+column_gap)
        fragment = body.crop(box)
        body_canvas.paste(fragment, (x, 0))
        body_boxes.append([x, 0, x+w, fragment.height])
    body = body_canvas

    word_lines = []
    for box in lines:
        strip = source.crop(box).convert('RGB')
        grey = strip.convert('L')
        ink = grey.point(lambda p: 255 if p < 175 else 0)
        bounds = ink.getbbox()
        if not bounds:
            raise ValueError('Reviewed headline line is empty')
        strip=strip.crop((0,bounds[1],strip.width,bounds[3]))
        grey=strip.convert('L');ink=grey.point(lambda p:255 if p<175 else 0)
        bounds=ink.getbbox()
        # Align the shirorekha across source lines before wrapping their words.
        rows = [sum(v < 175 for v in grey.crop((0, y, grey.width, y+1)).getdata()) for y in range(grey.height)]
        anchor = max(range(len(rows)), key=rows.__getitem__)
        gaps = []; begin = None
        for x in range(bounds[0], bounds[2]):
            empty = ink.crop((x, 0, x+1, ink.height)).getbbox() is None
            if empty and begin is None:
                begin = x
            elif not empty and begin is not None:
                if x-begin >= 3:
                    if not any(g[0]<=begin+box[0] and x+box[0]<=g[2] and min(g[3],box[3])>max(g[1],box[1]) for g in together):
                        gaps.append((begin, x))
                begin = None
        cursor = bounds[0]; words = []
        for left, right in gaps:
            if left > cursor:
                words.append(strip.crop((cursor, 0, left, strip.height)))
            cursor = right
        if bounds[2] > cursor:
            words.append(strip.crop((cursor, 0, bounds[2], strip.height)))
        word_lines.append((words, anchor, strip.height))
    above = max(a for _, a, _ in word_lines)
    below = max(height-a for _, a, height in word_lines)
    line_height = above+below
    gap = max(3, round(w*0.009))
    available = card_width/scale
    rows = []; row = []; width = 0
    for words, anchor, _ in word_lines:
        for word in words:
            if word.width > available:
                raise ValueError('A headline word cannot fit at the reviewed enlargement')
            if row and width+gap+word.width > available:
                rows.append((row, width)); row = []; width = 0
            if row:
                width += gap
            row.append((word, anchor)); width += word.width
    if row:
        rows.append((row, width))
    title = Image.new('RGB', (card_width, round(len(rows)*line_height*scale)), 'white')
    for i, (words, width) in enumerate(rows):
        x = (card_width-width*scale)/2
        for word, anchor in words:
            size = (max(1, round(word.width*scale)), max(1, round(word.height*scale)))
            title.paste(word.resize(size, Image.Resampling.LANCZOS), (round(x), round((i*line_height+above-anchor)*scale)))
            x += (word.width+gap)*scale
    title_bounds=title.convert('L').point(lambda p:255 if p<235 else 0).getbbox()
    title=title.crop((0,title_bounds[1],title.width,title_bounds[3]))
    spacing = review.get('spacing_pixels',max(10, round(w*0.018)))
    if type(spacing) is not int or not 0<=spacing<=60:
        raise ValueError('Invalid headline-to-body spacing')
    body_y=title.height+spacing
    if prefix_image is not None:
        if prefix_image.width>card_width:raise ValueError('Enlarged standfirst cannot fit the article width')
        prefix_meta['output_box_pixels']=[(card_width-prefix_image.width)//2,body_y,
            (card_width-prefix_image.width)//2+prefix_image.width,body_y+prefix_image.height]
        body_y+=prefix_image.height+spacing
    card = Image.new('RGB', (card_width, body_y+body.height), 'white')
    card.paste(title, (0, 0));card.paste(body, (0, body_y))
    if prefix_image is not None:
        card.paste(prefix_image,tuple(prefix_meta['output_box_pixels'][:2]))
    return card, {'method': 'original_printed_headline_pixels', 'headline_scale': scale,
                  'headline_lines': len(rows), 'headline_height': title.height,
                  'body_source_boxes': source_boxes, 'body_column_boxes': body_boxes,
                  'body_output_y': body_y,'standfirst':prefix_meta,
                  **({'body_text_pixels':prefix_meta['body_text_pixels']} if prefix_meta else {}),
                  'source_lines_pixels': lines, 'body_pixels_preserved': True}
