from rest_framework import serializers
from .models import Book, UserBook


class BookSerializer(serializers.ModelSerializer):
    cover_url = serializers.SerializerMethodField()
    ebook_url = serializers.SerializerMethodField()

    class Meta:
        model = Book
        fields = [
            'id',
            'google_books_id',
            'isbn_13',
            'title',
            'authors',
            'categories',
            'description',
            'published_year',
            'language',
            'page_count',
            'average_rating',
            'is_premium_ebook',
            'cover_url',
            'ebook_url',
        ]

    def get_cover_url(self, obj):
        return obj.display_cover or None

    def get_ebook_url(self, obj):
        return obj.display_ebook_url or None


class UserBookSerializer(serializers.ModelSerializer):
    book = BookSerializer(read_only=True)

    class Meta:
        model = UserBook
        fields = [
            'id',
            'book',
            'status',
            'is_favorite',
            'current_page',
            'started_at',
            'finished_at',
            'updated_at',
        ]