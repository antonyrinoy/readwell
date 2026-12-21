from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Book, UserBook
from .serializers import BookSerializer, UserBookSerializer


class BookListAPIView(generics.ListAPIView):
    serializer_class = BookSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        queryset = Book.objects.all().order_by('-cached_at')
        q = self.request.query_params.get('q', '').strip()
        if q:
            queryset = queryset.filter(
                Q(title__icontains=q)
                | Q(authors__icontains=q)
                | Q(categories__icontains=q)
            )
        return queryset


class UserLibraryAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        status_filter = request.query_params.get('status', '').strip().upper()
        entries = UserBook.objects.filter(user=request.user).select_related('book').order_by('-updated_at')
        if status_filter in ('TR', 'CR', 'R'):
            entries = entries.filter(status=status_filter)
        serializer = UserBookSerializer(entries, many=True)
        return Response(serializer.data)


class UserLibraryUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        book_id = request.data.get('book_id')
        new_status = request.data.get('status', 'TR').upper()
        is_favorite = request.data.get('is_favorite')
        current_page = request.data.get('current_page')

        if not book_id:
            return Response({'error': 'book_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if new_status not in ('TR', 'CR', 'R'):
            return Response({'error': 'Invalid status. Use TR, CR, or R.'}, status=status.HTTP_400_BAD_REQUEST)

        book = get_object_or_404(Book, id=book_id)
        entry, _ = UserBook.objects.get_or_create(user=request.user, book=book)

        entry.status = new_status
        now = timezone.now()
        if new_status == 'CR' and not entry.started_at:
            entry.started_at = now
        elif new_status == 'R':
            if not entry.started_at:
                entry.started_at = now
            entry.finished_at = now
            if book.page_count:
                entry.current_page = book.page_count

        if is_favorite is not None:
            entry.is_favorite = bool(is_favorite)
        if current_page is not None:
            try:
                entry.current_page = max(0, int(current_page))
            except (TypeError, ValueError):
                pass

        entry.save()
        return Response(UserBookSerializer(entry).data, status=status.HTTP_200_OK)

    class UserLibraryRemoveAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        book_id = request.data.get('book_id')
        if not book_id:
            return Response({'error': 'book_id is required.'}, status=status.HTTP_400_BAD_REQUEST)

        deleted, _ = UserBook.objects.filter(user=request.user, book_id=book_id).delete()
        if deleted:
            return Response({'removed': True}, status=status.HTTP_200_OK)
        return Response({'error': 'Book is not on your shelf.'}, status=status.HTTP_404_NOT_FOUND)