from django.contrib import admin

# Register your models here.
from django.contrib import admin
from .models import (
    User, Book, SearchLog, UserBook, Review, ReviewComment,
    ReviewReport, Notification, Subscription, ReadingBookmark,
    Achievement, UserAchievement, ChatMessage
)

@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ('email', 'full_name', 'is_approved', 'is_blocked', 'violation_count', 'is_staff')
    list_filter = ('is_approved', 'is_blocked', 'is_staff')
    search_fields = ('email', 'full_name')

@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    list_display = ('title', 'authors', 'isbn_13', 'is_premium_ebook', 'cached_at')
    list_filter = ('is_premium_ebook', 'language')
    search_fields = ('title', 'authors', 'isbn_13')

admin.site.register(SearchLog)
admin.site.register(UserBook)
admin.site.register(Review)
admin.site.register(ReviewComment)
admin.site.register(ReviewReport)
admin.site.register(Notification)
admin.site.register(Subscription)
admin.site.register(ReadingBookmark)
admin.site.register(Achievement)
admin.site.register(UserAchievement)
admin.site.register(ChatMessage)

from .models import BookView, HiddenRecommendation
admin.site.register(BookView)
admin.site.register(HiddenRecommendation)

from .models import Follow, UnblockAppeal, FocusTrack
admin.site.register(Follow)
admin.site.register(UnblockAppeal)
admin.site.register(FocusTrack)
