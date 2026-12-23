from .themes import (
    THEMES, STANDARD_THEMES, PREMIUM_THEMES, THEME_MAP,
    can_access_premium_themes, resolve_user_theme,
)


def unread_notifications(request):
    if request.user.is_authenticated:
        return {'unread_count': request.user.notifications.filter(is_read=False).count()}
    return {}


def theme_context(request):
    user = getattr(request, 'user', None)
    active_key = resolve_user_theme(user)
    active_obj = THEME_MAP[active_key]
    return {
        'rw_themes': THEMES,
        'rw_standard_themes': STANDARD_THEMES,
        'rw_premium_themes': PREMIUM_THEMES,
        'active_theme': active_key,
        'active_theme_obj': active_obj,
        'active_bs_theme': active_obj['bs_theme'],
        'can_use_premium_themes': can_access_premium_themes(user),
    }
