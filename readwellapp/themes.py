from django.utils import timezone

THEMES = [
    {
        'key': 'light',
        'name': 'Classic Light',
        'tagline': 'Warm alabaster & terracotta',
        'bs_theme': 'light',
        'premium': False,
        'swatches': ['#FAF8F5', '#FFFFFF', '#C2410C', '#1E293B'],
    },
    {
        'key': 'dark',
        'name': 'Classic Dark',
        'tagline': 'Charcoal & ember glow',
        'bs_theme': 'dark',
        'premium': False,
        'swatches': ['#141619', '#1E2126', '#EA580C', '#F1F5F9'],
    },
    {
        'key': 'sepia',
        'name': 'Parchment Sepia',
        'tagline': 'Warm paper for long reading',
        'bs_theme': 'light',
        'premium': True,
        'swatches': ['#EFE2C6', '#FBF4E4', '#9A5117', '#3A2A1A'],
    },
    {
        'key': 'forest',
        'name': 'Evergreen Library',
        'tagline': 'Deep pine & soft emerald',
        'bs_theme': 'dark',
        'premium': True,
        'swatches': ['#0B1914', '#122920', '#22C55E', '#E9F6EF'],
    },
    {
        'key': 'midnight',
        'name': 'Midnight Ink',
        'tagline': 'Indigo night & starlight',
        'bs_theme': 'dark',
        'premium': True,
        'swatches': ['#0A0F24', '#131B3A', '#818CF8', '#E8ECFF'],
    },
    {
        'key': 'rose',
        'name': 'Velvet Rose',
        'tagline': 'Soft blush & plum berry',
        'bs_theme': 'light',
        'premium': True,
        'swatches': ['#F8E5EA', '#FFF8FA', '#BE185D', '#351926'],
    },
    {
        'key': 'ocean',
        'name': 'Coastal Calm',
        'tagline': 'Sea-glass mist & teal',
        'bs_theme': 'light',
        'premium': True,
        'swatches': ['#DCF0F6', '#F4FBFE', '#0284C7', '#0C2A3B'],
    },
]

THEME_MAP = {t['key']: t for t in THEMES}
STANDARD_THEMES = [t for t in THEMES if not t['premium']]
PREMIUM_THEMES = [t for t in THEMES if t['premium']]
DEFAULT_THEME_KEY = 'light'


def can_access_premium_themes(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_staff:
        return True
    from .models import Subscription
    sub = Subscription.objects.filter(user=user).first()
    if not sub or not sub.is_premium:
        return False
    if sub.end_date is not None and sub.end_date < timezone.now():
        return False
    return True


def resolve_user_theme(user):
    if not user or not user.is_authenticated:
        return DEFAULT_THEME_KEY
    key = getattr(user, 'preferred_theme', DEFAULT_THEME_KEY) or DEFAULT_THEME_KEY
    theme = THEME_MAP.get(key)
    if not theme:
        return DEFAULT_THEME_KEY
    if theme['premium'] and not can_access_premium_themes(user):
        return DEFAULT_THEME_KEY
    return key
