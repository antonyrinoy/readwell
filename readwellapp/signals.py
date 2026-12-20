from django.db.models.signals import post_save, post_migrate
from django.dispatch import receiver
from .models import (
    User, Review, ReviewComment, ReviewReport, UserBook,
    Notification, Subscription, Achievement, UserAchievement
)


def grant_achievement(user, slug):
    achievement = Achievement.objects.filter(slug=slug).first()
    if achievement:
        _, created = UserAchievement.objects.get_or_create(user=user, achievement=achievement)
        if created:
            Notification.objects.create(
                recipient=user,
                message=f"Achievement Unlocked: {achievement.title}!",
                link="/profile/"
            )


@receiver(post_save, sender=User)
def ensure_user_subscription(sender, instance, created, **kwargs):
    if created:
        Subscription.objects.get_or_create(user=instance)


@receiver(post_save, sender=Review)
def handle_review_created(sender, instance, created, **kwargs):
    if created:
        review_count = Review.objects.filter(user=instance.user).count()
        if review_count >= 1:
            grant_achievement(instance.user, 'first-review')
        if review_count >= 5:
            grant_achievement(instance.user, 'five-reviews')


@receiver(post_save, sender=UserBook)
def handle_book_read_achievements(sender, instance, **kwargs):
    if instance.status == 'R':
        read_count = UserBook.objects.filter(user=instance.user, status='R').count()
        if read_count >= 1:
            grant_achievement(instance.user, 'first-book')
        if read_count >= 10:
            grant_achievement(instance.user, 'read-10-books')


@receiver(post_save, sender=ReviewComment)
def notify_on_comment(sender, instance, created, **kwargs):
    if not created:
        return
    if instance.parent and instance.parent.user != instance.user:
        Notification.objects.create(
            recipient=instance.parent.user,
            message=f"{instance.user.full_name} replied to your comment on '{instance.review.book.title}'.",
            link="/explore/"
        )
    elif instance.review.user != instance.user:
        Notification.objects.create(
            recipient=instance.review.user,
            message=f"{instance.user.full_name} commented on your review of '{instance.review.book.title}'.",
            link="/explore/"
        )


@receiver(post_save, sender=ReviewReport)
def handle_review_report(sender, instance, created, **kwargs):
    if not created:
        return
    review = instance.review
    if review.reports.count() >= 3 and not review.is_hidden:
        review.is_hidden = True
        review.save()

        author = review.user
        author.violation_count += 1
        if author.violation_count >= 3:
            author.is_blocked = True
            author.is_active = False
        author.save()

        Notification.objects.create(
            recipient=author,
            message=f"Your review on '{review.book.title}' was hidden after multiple reports.",
            link="/profile/"
        )


@receiver(post_migrate)
def seed_default_achievements(sender, **kwargs):
    if sender.name != 'readwellapp':
        return
    defaults = [
        ('first-book', 'First Page Turned', 'Completed your first book.', 'bi-book'),
        ('read-10-books', 'Bookworm', 'Completed 10 books in your library.', 'bi-award-fill'),
        ('first-review', 'Critic Debut', 'Published your first book review.', 'bi-chat-quote-fill'),
        ('five-reviews', 'Prolific Critic', 'Published 5 book reviews.', 'bi-stars'),
    ]
    for slug, title, desc, icon in defaults:
        Achievement.objects.get_or_create(
            slug=slug,
            defaults={'title': title, 'description': desc, 'icon': icon}
        )


# ===================== Recommendation cache (added) =====================
from django.db.models.signals import post_save as _rw_post_save, post_delete as _rw_post_delete
from .models import UserBook as _RWUserBook, Review as _RWReview, SearchLog as _RWSearchLog, HiddenRecommendation as _RWHidden
from .recommender import invalidate as _rw_invalidate_recs


def _rw_drop_recs_cache(sender, instance, **kwargs):
    uid = getattr(instance, 'user_id', None)
    if uid:
        _rw_invalidate_recs(uid)


for _m in (_RWUserBook, _RWReview, _RWSearchLog, _RWHidden):
    _rw_post_save.connect(_rw_drop_recs_cache, sender=_m, dispatch_uid=f'rw_recs_save_{_m.__name__}')
    _rw_post_delete.connect(_rw_drop_recs_cache, sender=_m, dispatch_uid=f'rw_recs_del_{_m.__name__}')
