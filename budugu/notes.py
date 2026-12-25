"""Keep timestamped journal entries readable across tracker views."""
import re


TIME = r'(?:0?[1-9]|1[0-2])(?:[:.]?[0-5][0-9])?[ \t]*(?:am|pm)|(?:[01]?[0-9]|2[0-3]):[0-5][0-9]'
TIMESTAMP = rf'(?:{TIME})(?:[ \t]*[–—-][ \t]*(?:{TIME}))?[ \t]*:(?=\s|$)'
INLINE_TIMESTAMP = re.compile(rf'(?<=\S)[ \t]+(?={TIMESTAMP})', re.IGNORECASE)


def format_note(text):
    return INLINE_TIMESTAMP.sub('\n\n', text)
