"""Render a square share card using the original photo and saved nutrition."""

from io import BytesIO
from pathlib import Path
from textwrap import shorten

from PIL import Image, ImageDraw, ImageFont, ImageOps


SIZE = 1080
FONT = Path(__file__).with_name('mealify_assets')/'Inter.ttf'
INK = '#f8f8ee'
MUTED = '#c9cdc1'
ACCENT = '#dcf88b'


def typeface(size, weight):
    font = ImageFont.truetype(FONT,size)
    font.set_variation_by_axes([max(14,min(size,32)),weight])
    return font


def photo_canvas(content):
    try:
        with Image.open(BytesIO(content),formats=('JPEG','PNG','WEBP')) as original:
            if original.width*original.height>24_000_000:
                raise ValueError('The photo is too large. Send a smaller version.')
            upright = ImageOps.exif_transpose(original).convert('RGB')
    except (OSError,Image.DecompressionBombError) as exc:
        raise ValueError('I could not open that image. Send it as a Telegram photo.') from exc
    return ImageOps.fit(upright,(SIZE,SIZE),Image.Resampling.LANCZOS)


def draw_title(draw, name):
    name = shorten(name,width=170,placeholder='…')
    for size in (68,60,52,44,38):
        font = typeface(size,700)
        if draw.textlength(name,font=font)<=920:
            lines = [name]
            break
        words = name.split()
        pairs = [(' '.join(words[:i]),' '.join(words[i:])) for i in range(1,len(words))]
        for first,second in sorted(pairs,key=lambda pair:abs(len(pair[0])-len(pair[1]))):
            if max(draw.textlength(line,font=font) for line in (first,second))<=920:
                lines = [first,second]
                break
        else:
            continue
        break
    else:
        while draw.textlength(name+'…',font=font)>920:
            name = name[:-1]
        lines = [name.rstrip('… ')+'…']
    for offset,line in enumerate(reversed(lines)):
        draw.text((540,893-offset*(size+8)),line,font=font,fill=INK,anchor='ms')


def draw_stats(draw, meal):
    stats = [('kcal','KCAL'),('protein','PROTEIN'),('carbs','CARBS'),('fat','FAT')]
    if meal.get('fiber') is not None:
        stats.append(('fiber','FIBER'))
    width = 936/len(stats)
    label_font = typeface(23,650)
    unit_font = typeface(24,600)
    draw.line((72,921,1008,921),fill='#74786a',width=2)
    for i,(key,label) in enumerate(stats):
        x = 72+(i+0.5)*width
        if i:
            edge = round(72+i*width)
            draw.line((edge,947,edge,1014),fill='#53584e',width=2)
        number = f"{meal[key]:,.1f}".removesuffix('.0')
        unit = '' if key=='kcal' else ' g'
        color = ACCENT if key=='kcal' else INK
        for size in (52,48,44,40,36,32,28):
            number_font = typeface(size,750)
            digits = draw.textlength(number,font=number_font)
            total = digits+draw.textlength(unit,font=unit_font)
            if total<=width-22:
                break
        start = x-total/2
        draw.text((start,980),number,font=number_font,fill=color,anchor='ls')
        draw.text((start+digits,980),unit,font=unit_font,fill=MUTED,anchor='ls')
        draw.text((x,1016),label,font=label_font,fill=MUTED,anchor='ms')


def render_card(content, meal):
    image = photo_canvas(content)
    # Ease in the shade beneath the type, leaving the centre of the photo clear.
    shade = Image.new('L',(1,SIZE))
    shade.putdata([round(251*min(1,max(0,(y-458)/522))**1.35) for y in range(SIZE)])
    image.paste('#111610',(0,0,SIZE,SIZE),shade.resize((SIZE,SIZE)))
    draw = ImageDraw.Draw(image,'RGBA')
    draw.rounded_rectangle((52,51,230,103),radius=26,fill=(17,22,16,218),outline=(248,248,238,90),width=1)
    draw.ellipse((72,72,83,83),fill=ACCENT)
    draw.text((148,77),'BUDUGU',font=typeface(24,750),fill=INK,anchor='mm')
    draw_title(draw,meal['name'])
    draw_stats(draw,meal)

    output = BytesIO()
    image.save(output,'JPEG',quality=93,subsampling=0,optimize=True)
    return output.getvalue()
