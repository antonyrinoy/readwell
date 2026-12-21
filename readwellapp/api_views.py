from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Book, UserBook
from .serializers import BookSerializer, UserBookSerializer

from datetime import timedelta
from django.conf import settings
from .models import Notification, Subscription
from .views import get_razorpay_client
from .recommender import build_home_recommendations
from django.db.models import Count
from django.db.models.functions import TruncMonth
from .models import Review, UserAchievement
from .views import _is_user_premium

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

class PremiumStatusAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        sub, _ = Subscription.objects.get_or_create(user=request.user)
        is_premium = sub.check_active()
        return Response({
            'is_premium': is_premium,
            'is_staff': request.user.is_staff or request.user.is_superuser,
            'end_date': sub.end_date.isoformat() if sub.end_date else None,
        })


class PremiumCreateOrderAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not settings.RAZORPAY_KEY_ID or 'your_key' in settings.RAZORPAY_KEY_ID:
            return Response(
                {'error': 'Razorpay keys are not configured.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            order = get_razorpay_client().order.create({
                'amount': 19900,
                'currency': 'INR',
                'payment_capture': 1,
            })
        except Exception as e:
            print(f"[Razorpay Order Error]: {e}")
            return Response(
                {'error': 'Could not start checkout. Please try again.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        sub, _ = Subscription.objects.get_or_create(user=request.user)
        sub.razorpay_order_id = order['id']
        sub.save(update_fields=['razorpay_order_id'])

        return Response({
            'order_id': order['id'],
            'amount': order['amount'],
            'currency': 'INR',
            'key': settings.RAZORPAY_KEY_ID,
        })


class PremiumVerifyPaymentAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        order_id = request.data.get('razorpay_order_id', '')
        payment_id = request.data.get('razorpay_payment_id', '')
        signature = request.data.get('razorpay_signature', '')

        sub, _ = Subscription.objects.get_or_create(user=request.user)
        if not order_id or order_id != sub.razorpay_order_id:
            return Response(
                {'success': False, 'error': 'This payment does not match your checkout.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not payment_id or Subscription.objects.filter(razorpay_payment_id=payment_id).exists():
            return Response(
                {'success': False, 'error': 'This payment was already used.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            client = get_razorpay_client()
            client.utility.verify_payment_signature({
                'razorpay_order_id': order_id,
                'razorpay_payment_id': payment_id,
                'razorpay_signature': signature,
            })
        except Exception:
            return Response(
                {'success': False, 'error': 'Payment signature could not be verified.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        now = timezone.now()
        renewing = bool(sub.is_premium and sub.end_date and sub.end_date > now)
        base = sub.end_date if renewing else now
        sub.is_premium = True
        sub.razorpay_payment_id = payment_id
        if not renewing:
            sub.start_date = now
        sub.end_date = base + timedelta(days=30)
        sub.save()

        Notification.objects.create(
            recipient=request.user,
            message=(
                "Premium renewed. 30 more days added."
                if renewing
                else "Welcome to ReadWell Premium! Your 30-day ebook pass is active."
            ),
            link="/premium/",
        )
        return Response({
            'success': True,
            'is_premium': True,
            'end_date': sub.end_date.isoformat(),
        })




def _serialize_rec_list(items, request):
    out = []
    for item in items:
        out.append({
            'book': BookSerializer(item['book'], context={'request': request}).data,
            'match': item.get('match'),
            'reasons': [{'kind': k, 'text': t} for k, t in item.get('reasons', [])],
        })
    return out


class DiscoverAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        refresh = request.query_params.get('refresh') in ('1', 'true', 'yes')
        data = build_home_recommendations(request.user, refresh=refresh)

        because = []
        for row in data.get('because', []):
            because.append({
                'anchor_title': row['anchor_title'],
                'loved': row.get('loved', False),
                'items': _serialize_rec_list(row.get('items', []), request),
            })

        return Response({
            'personal': data.get('personal', False),
            'taste': data.get('taste', {}),
            'signal_count': data.get('signal_count', 0),
            'unlock_target': data.get('unlock_target', 5),
            'top_picks': _serialize_rec_list(data.get('top_picks', []), request),
            'because': because,
            'authors': _serialize_rec_list(data.get('authors', []), request),
            'crowd': _serialize_rec_list(data.get('crowd', []), request),
            'surprise': _serialize_rec_list(data.get('surprise', []), request),
            'popular': _serialize_rec_list(data.get('popular', []), request),
        })



from .models import Notification, UserAchievement, Review, UserBook
from django.db.models.functions import TruncMonth
from django.db.models import Count


class ProfileAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        current_year = timezone.now().year
        read_entries = UserBook.objects.filter(user=user, status='R').select_related('book')
        read_this_year = read_entries.filter(finished_at__year=current_year).count()
        goal = user.yearly_reading_goal or 12
        goal_percent = min(100, int((read_this_year / goal) * 100))

        # Genre breakdown
        genre_counts = {}
        for entry in read_entries:
            primary_genre = (entry.book.categories or 'General').split(',')[0].strip()
            genre_counts[primary_genre] = genre_counts.get(primary_genre, 0) + 1

        # Monthly activity for current year
        monthly_qs = (
            read_entries.filter(finished_at__year=current_year)
            .annotate(month=TruncMonth('finished_at'))
            .values('month')
            .annotate(count=Count('id'))
        )
        month_map = {m['month'].month: m['count'] for m in monthly_qs if m['month']}
        month_labels = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
        month_data = [month_map.get(i, 0) for i in range(1, 13)]

        # Achievements
        achievements = [
            {
                'id': ua.id,
                'title': ua.achievement.title,
                'description': ua.achievement.description,
                'icon': ua.achievement.icon,
                'is_featured': ua.is_featured,
                'unlocked_at': ua.unlocked_at.strftime('%b %d, %Y'),
            }
            for ua in UserAchievement.objects.filter(user=user).select_related('achievement')
        ]

        # User reviews
        reviews = [
            {
                'id': r.id,
                'book_title': r.book.title,
                'rating': r.rating,
                'content': r.content,
                'created_at': r.created_at.strftime('%b %d, %Y'),
            }
            for r in Review.objects.filter(user=user).select_related('book').order_by('-created_at')
        ]

        return Response({
            'username': user.username,
            'email': user.email,
            'full_name': user.full_name,
            'bio': user.bio or '',
            'initials': user.get_avatar_initials(),
            'yearly_reading_goal': goal,
            'show_read_books': user.show_read_books,
            'read_count': read_entries.count(),
            'read_this_year': read_this_year,
            'goal_percent': goal_percent,
            'is_premium': _is_user_premium(user),
            'genres': genre_counts,
            'monthly': [{'label': month_labels[i], 'count': month_data[i]} for i in range(12)],
            'achievements': achievements,
            'reviews': reviews,
        })

    def patch(self, request):
        user = request.user
        data = request.data
        if 'full_name' in data and str(data['full_name']).strip():
            user.full_name = str(data['full_name']).strip()
        if 'bio' in data:
            user.bio = str(data['bio']).strip()[:500]
        if 'show_read_books' in data:
            user.show_read_books = bool(data['show_read_books'])
        if 'yearly_reading_goal' in data:
            try:
                g = int(data['yearly_reading_goal'])
                if g > 0:
                    user.yearly_reading_goal = g
            except (ValueError, TypeError):
                pass
        user.save()
        return Response({'ok': True})


class NotificationsAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = Notification.objects.filter(recipient=request.user).order_by('-created_at')[:40]
        items = [
            {
                'id': n.id,
                'message': n.message,
                'link': n.link,
                'is_read': n.is_read,
                'created_at': n.created_at.strftime('%b %d, %Y'),
            }
            for n in qs
        ]
        unread_count = Notification.objects.filter(recipient=request.user, is_read=False).count()
        return Response({'unread_count': unread_count, 'notifications': items})


class NotificationsMarkReadAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
        return Response({'ok': True})