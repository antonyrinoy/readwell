from django.db import models
from django.contrib.auth.models import AbstractUser
from django.conf import settings
from django.utils import timezone
from django.core.files.storage import FileSystemStorage
from cloudinary_storage.storage import RawMediaCloudinaryStorage


def get_ebook_storage():
    """Use local storage during development and Cloudinary raw storage in production."""
    if settings.DEBUG:
        return FileSystemStorage()
    return RawMediaCloudinaryStorage()


class User(AbstractUser):
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=255)
    bio = models.TextField(blank=True, max_length=500)
    avatar = models.ImageField(upload_to='avatars/', blank=True, null=True)

    # Approval & Auto-Moderation
    is_approved = models.BooleanField(default=False)
    is_blocked = models.BooleanField(default=False)
    blocked_at = models.DateTimeField(null=True, blank=True)
    blocked_reason = models.CharField(max_length=255, blank=True, default='')
    violation_count = models.PositiveIntegerField(default=0)

    # Reading Goal
    yearly_reading_goal = models.PositiveIntegerField(default=12)

    # Privacy: when False, other readers only see the profile (name, bio, reviews), not the read list.
    show_read_books = models.BooleanField(default=False)

    # Reading Theme Preference (standard or premium-only)
    preferred_theme = models.CharField(max_length=20, default='light')

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username', 'full_name']

    def __str__(self):
        return self.email

    def get_avatar_initials(self):
        return self.full_name[0].upper() if self.full_name else 'U'


class Book(models.Model):
    google_books_id = models.CharField(max_length=100, unique=True, db_index=True)
    isbn_13 = models.CharField(max_length=20, blank=True, null=True, db_index=True)
    title = models.CharField(max_length=255)
    authors = models.CharField(max_length=255, default="Unknown Author")
    categories = models.CharField(max_length=255, blank=True, default="General")
    description = models.TextField(blank=True)
    cover_url = models.TextField(blank=True, null=True)
    published_year = models.CharField(max_length=10, blank=True)
    language = models.CharField(max_length=10, default="en")
    page_count = models.PositiveIntegerField(default=0)
    average_rating = models.FloatField(default=0.0)

    # Premium Ebook / PDF Uploads
    is_premium_ebook = models.BooleanField(default=False)
    ebook_file = models.FileField(
        upload_to='ebooks/',
        storage=get_ebook_storage,
        blank=True,
        null=True,
    )
    cover_image = models.ImageField(upload_to='covers/', blank=True, null=True)
    cached_at = models.DateTimeField(auto_now=True)

    @property
    def display_cover(self):
        if self.cover_image:
            return self.cover_image.url
        return self.cover_url or ''

    @property
    def display_ebook_url(self):
        if not self.ebook_file:
            return ''
        url = self.ebook_file.url
        if settings.DEBUG:
            return url
        # Ensure raw delivery while keeping /media/ intact for Cloudinary uploads
        return url.replace('/image/upload/', '/raw/upload/')


class SearchLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='search_logs')
    query = models.CharField(max_length=255)
    searched_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.email}: {self.query}"


class UserBook(models.Model):
    STATUS_CHOICES = [
        ('TR', 'To Read'),
        ('CR', 'Currently Reading'),
        ('R', 'Read'),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='library_books')
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name='user_entries')
    status = models.CharField(max_length=2, choices=STATUS_CHOICES, default='TR')
    is_favorite = models.BooleanField(default=False)
    current_page = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(blank=True, null=True)
    finished_at = models.DateTimeField(blank=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('user', 'book')

    def __str__(self):
        return f"{self.user.full_name} - {self.book.title} ({self.status})"


class Review(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews')
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name='reviews')
    rating = models.PositiveSmallIntegerField(default=5)
    content = models.TextField()
    is_hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.full_name} on {self.book.title}"


class ReviewComment(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name='comments')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    parent = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='replies')
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)


class ReviewReport(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name='reports')
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    reason = models.CharField(max_length=255, default="Inappropriate content")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('review', 'reported_by')


class Notification(models.Model):
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notifications')
    message = models.CharField(max_length=255)
    link = models.CharField(max_length=255, blank=True, default='/')
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


class Subscription(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='subscription')
    is_premium = models.BooleanField(default=False)
    razorpay_order_id = models.CharField(max_length=100, blank=True)
    razorpay_payment_id = models.CharField(max_length=100, blank=True)
    start_date = models.DateTimeField(null=True, blank=True)
    end_date = models.DateTimeField(null=True, blank=True)

    def check_active(self):
        if self.is_premium and self.end_date and self.end_date < timezone.now():
            self.is_premium = False
            self.save()
        return self.is_premium


class ReadingBookmark(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    book = models.ForeignKey(Book, on_delete=models.CASCADE)
    last_page = models.PositiveIntegerField(default=1)
    total_pages = models.PositiveIntegerField(default=1)
    audio_sentence = models.PositiveIntegerField(default=0)  # sentence index on last_page (audiobook)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('user', 'book')


class Achievement(models.Model):
    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=100)
    description = models.CharField(max_length=255)
    icon = models.CharField(max_length=50, default="bi-award")


class UserAchievement(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='achievements')
    achievement = models.ForeignKey(Achievement, on_delete=models.CASCADE)
    unlocked_at = models.DateTimeField(auto_now_add=True)
    is_featured = models.BooleanField(default=True)

    class Meta:
        unique_together = ('user', 'achievement')


class ChatMessage(models.Model):
    """One turn of the floating ReadWell chatbot. Belongs to a user, or to an
    anonymous browser session when nobody is logged in."""
    ROLE_CHOICES = (('user', 'User'), ('assistant', 'Assistant'))

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.CASCADE, related_name='chat_messages')
    session_key = models.CharField(max_length=40, blank=True, db_index=True)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f"{self.role}: {self.content[:40]}"


# ===================== Recommendation system (added) =====================
from django.conf import settings as _rw_settings
from django.utils import timezone as _rw_tz


class BookView(models.Model):
    """Implicit interest signal: the user opened this book's details."""
    user = models.ForeignKey(_rw_settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='book_views')
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name='views')
    view_count = models.PositiveIntegerField(default=1)
    last_viewed = models.DateTimeField(default=_rw_tz.now)

    class Meta:
        unique_together = ('user', 'book')


class HiddenRecommendation(models.Model):
    """'Not interested' feedback: never recommend this book again."""
    user = models.ForeignKey(_rw_settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='hidden_recs')
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name='hidden_by')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'book')


# ===================== Follow (added) =====================
from django.conf import settings as _soc_settings


class UnblockAppeal(models.Model):
    """Appeal / ticket submitted by a blocked user requesting admin review."""
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='appeals')
    message = models.TextField(max_length=1000)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='pending')
    admin_note = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Appeal by {self.user.email} ({self.status})"


class Follow(models.Model):
    """follower -> following. Powers the follow button, the feed and 'loved by readers you follow'."""
    follower = models.ForeignKey(_soc_settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='following_links')
    following = models.ForeignKey(_soc_settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='follower_links')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('follower', 'following')

    def __str__(self):
        return f"{self.follower_id} -> {self.following_id}"


def get_focus_storage():
    """Use local storage during development and Cloudinary raw storage in production."""
    if settings.DEBUG:
        return FileSystemStorage()
    return RawMediaCloudinaryStorage()


class FocusTrack(models.Model):
    """Admin-uploaded ambient MP3 tracks for Premium/staff reading & listening."""
    name = models.CharField(max_length=60)
    audio = models.FileField(upload_to='focus/', storage=get_focus_storage)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name
