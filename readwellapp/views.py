import re
import requests
import urllib.error
import urllib.parse
import urllib.request
from django.core.cache import cache
from django.http import FileResponse, Http404, HttpResponseForbidden
from pathlib import Path
import json
import random
from datetime import timedelta
from django.conf import settings
from django.utils import timezone
from django.shortcuts import render, redirect, get_object_or_404
from django.template.loader import render_to_string
from django.http import HttpResponse
from .models import BookView, HiddenRecommendation
from .recommender import (
    build_home_recommendations, expand_pool, invalidate as invalidate_recs,
    reader_compatibility, picks_from_reader_shelf,
)
from django.http import JsonResponse
from django.urls import reverse
from django.contrib.auth import login, logout, authenticate, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.db.models import Count, Q, Case, When
from django.db.models.functions import TruncDay, TruncMonth
from .models import (
    User, Book, SearchLog, UserBook, Review, ReviewComment,
    ReviewReport, Notification, Subscription, ReadingBookmark, UserAchievement,
    ChatMessage, UnblockAppeal, FocusTrack
)
from .services import (
    search_and_cache_books, get_or_fetch_book, get_recommended_books,
    ask_ai_concierge, get_razorpay_client
)

ALL_CATEGORIES = ['Fiction', 'Science', 'History', 'Mystery', 'Poetry', 'Biography', 'Technology', 'Travel', 'Self-Help']


def _is_user_premium(user):
    sub, _ = Subscription.objects.get_or_create(user=user)
    was_active = sub.is_premium
    active = sub.check_active()
    if was_active and not active:
        Notification.objects.create(
            recipient=user,
            message="Your ReadWell Premium subscription has expired. Renew anytime from your account.",
            link="/premium/"
        )
    elif active and sub.end_date and (sub.end_date - timezone.now()).days <= 3:
        msg = f"Your Premium subscription expires in {max(1, (sub.end_date - timezone.now()).days)} day(s)."
        if not Notification.objects.filter(recipient=user, message=msg).exists():
            Notification.objects.create(recipient=user, message=msg, link="/premium/")
    return active


def _serialize_books(books):
    return [
        {
            'id': b.id,
            'google_books_id': b.google_books_id,
            'title': b.title,
            'authors': b.authors,
            'categories': b.categories,
            'cover_url': b.cover_url or '',
            'published_year': b.published_year,
            'average_rating': b.average_rating,
            'is_premium_ebook': b.is_premium_ebook and bool(b.ebook_file),
        }
        for b in books
    ]


# --- AUTHENTICATION ---

def register_request(request):
    if request.method == "POST":
        email = request.POST.get('email', '').strip().lower()
        full_name = request.POST.get('full_name', '').strip()
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')

        if not email or not full_name or len(password) < 6:
            messages.error(request, "Please fill all fields (password must be at least 6 characters).")
            return redirect('register')

        if password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return redirect('register')

        if User.objects.filter(email=email).exists():
            messages.error(request, "This email is already registered.")
            return redirect('register')

        base_username = email.split('@')[0]
        username = base_username
        counter = 1
        while User.objects.filter(username=username).exists():
            username = f"{base_username}{counter}"
            counter += 1

        user = User.objects.create_user(
            username=username, email=email, full_name=full_name, password=password
        )
        user.is_approved = False
        user.save()

        messages.success(request, "Account requested! Please wait for admin approval.")
        return redirect('login')
    return render(request, 'register.html')


def _auto_delete_days():
    return getattr(settings, 'BLOCKED_AUTO_DELETE_DAYS', 30)


def _blocked_deadline_info(user):
    """Return (delete_on datetime, days_left int) for a blocked user."""
    days = _auto_delete_days()
    base = user.blocked_at or timezone.now()
    delete_on = base + timedelta(days=days)
    remaining_secs = (delete_on - timezone.now()).total_seconds()
    days_left = max(0, int((remaining_secs + 86399) // 86400)) if remaining_secs > 0 else 0
    return delete_on, days_left


def _permanently_delete_user(user):
    """Delete a user's avatar file (best-effort) and permanently remove the DB row."""
    if user.avatar:
        try:
            user.avatar.delete(save=False)
        except Exception:
            pass
    user.delete()


def purge_expired_blocked_users(force=False):
    """Delete blocked non-staff accounts past retention period with no pending appeal."""
    cache_key = 'rw_purge_blocked_ts'
    if not force and cache.get(cache_key):
        return 0
    try:
        now = timezone.now()
        # Ensure legacy blocked rows have a timestamp so they get a full grace period.
        User.objects.filter(is_blocked=True, blocked_at__isnull=True).update(blocked_at=now)
        cutoff = now - timedelta(days=_auto_delete_days())
        expired = (
            User.objects.filter(is_blocked=True, is_staff=False, blocked_at__lte=cutoff)
            .exclude(appeals__status='pending')
            .distinct()
        )
        count = 0
        for u in list(expired):
            _permanently_delete_user(u)
            count += 1
        cache.set(cache_key, now.isoformat(), 6 * 3600)
        return count
    except Exception as exc:
        print(f"[Auto-purge blocked users failed]: {exc}")
        return 0


def _build_blocked_login_context(user):
    if not user.blocked_at:
        user.blocked_at = timezone.now()
        user.save(update_fields=['blocked_at'])
    delete_on, days_left = _blocked_deadline_info(user)
    latest_appeal = user.appeals.first()
    has_pending = user.appeals.filter(status='pending').exists()
    return {
        'blocked_info': {
            'email': user.email,
            'full_name': user.full_name,
            'reason': user.blocked_reason or 'Blocked by moderator due to policy violations.',
            'blocked_at': user.blocked_at,
            'delete_on': delete_on,
            'days_left': days_left,
            'violation_count': user.violation_count,
            'latest_appeal': latest_appeal,
            'has_pending_appeal': has_pending,
            'auto_delete_days': _auto_delete_days(),
        }
    }


def login_view(request):
    purge_expired_blocked_users()
    if request.method == "POST":
        email = request.POST.get('email', '').strip().lower()
        password = request.POST.get('password', '')
        existing_user = User.objects.filter(email=email).first()

        if existing_user and existing_user.is_blocked:
            if existing_user.check_password(password):
                ctx = _build_blocked_login_context(existing_user)
                ctx['prefill_email'] = email
                ctx['prefill_password'] = password
                return render(request, 'login.html', ctx)
            messages.error(request, "Invalid email or password.")
            return render(request, 'login.html')

        user = authenticate(request, username=email, password=password)
        if user is not None:
            if user.is_staff:
                login(request, user)
                return redirect('admin_panel')
            elif user.is_approved:
                login(request, user)
                _is_user_premium(user)
                return redirect('home')
            else:
                messages.error(request, "Your account is pending admin approval.")
        else:
            messages.error(request, "Invalid email or password.")
    return render(request, 'login.html')


@require_POST
def submit_appeal(request):
    email = request.POST.get('email', '').strip().lower()
    password = request.POST.get('password', '')
    note = request.POST.get('message', '').strip()[:1000]

    user = User.objects.filter(email=email, is_blocked=True, is_staff=False).first()
    if not user or not user.check_password(password):
        messages.error(request, "Could not verify your account credentials. Please sign in again to submit an appeal.")
        return redirect('login')

    if user.appeals.filter(status='pending').exists():
        messages.info(request, "You already have a pending appeal under review.")
    elif len(note) < 5:
        messages.error(request, "Please write a brief explanation (at least 5 characters) for your appeal.")
    else:
        UnblockAppeal.objects.create(user=user, message=note)
        messages.success(request, "Your appeal ticket has been submitted to the admin team. Automatic deletion is paused while it is reviewed.")

    ctx = _build_blocked_login_context(user)
    ctx['prefill_email'] = email
    ctx['prefill_password'] = password
    return render(request, 'login.html', ctx)


# --- DISCOVERY & HOME FEED ---

@login_required
def home(request):
    category = request.GET.get('category') or random.choice(['Fiction', 'Science', 'Mystery', 'History', 'Technology'])
    try:
        page = int(request.GET.get('page', 0))
    except ValueError:
        page = 0

    books = search_and_cache_books(f"subject:{category}", max_results=18, start_index=page * 18)

    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'books': _serialize_books(books), 'category': category, 'next_page': page + 1})

    recommended_books = get_recommended_books(request.user, limit=6)
    recs = build_home_recommendations(request.user)
    ebooks = Book.objects.filter(is_premium_ebook=True).exclude(ebook_file='')[:6]

    return render(request, 'home.html', {
        'books': books,
        'category': category,
        'recommended_books': recommended_books,
        'recs': recs,
        'ebooks': ebooks,
    })


@login_required
def explore(request):
    q_text = request.GET.get('q', '').strip()
    category = request.GET.get('category', '').strip()
    author = request.GET.get('author', '').strip()
    year = request.GET.get('year', '').strip()
    language = request.GET.get('language', '').strip()
    min_rating = request.GET.get('rating', '').strip()
    sort_by = request.GET.get('sort', 'relevance')

    try:
        page = int(request.GET.get('page', 0))
    except ValueError:
        page = 0

    books = []
    has_filters = any([q_text, category, author, year, language, min_rating])

    if has_filters:
        if q_text and page == 0:
            SearchLog.objects.create(user=request.user, query=q_text)

        if q_text.isdigit() and len(q_text) in (10, 13):
            api_query = f"isbn:{q_text}"
        else:
            parts = []
            if q_text:
                parts.append(q_text)
            if category:
                parts.append(f"subject:{category}")
            if author:
                parts.append(f"inauthor:{author}")
            api_query = " ".join(parts) or "subject:Fiction"

        # 1. Fetch live results from Google Books (and cache them in SQLite)
        live_books = search_and_cache_books(api_query, max_results=24, start_index=page * 24)

        # 2. On page 0, also pull matching books already cached in SQLite (especially reviewed ones!)
        merged = {}
        if page == 0:
            local_qs = Book.objects.annotate(review_count=Count('reviews'))
            if q_text:
                if q_text.isdigit() and len(q_text) in (10, 13):
                    local_qs = local_qs.filter(isbn_13__icontains=q_text)
                else:
                    local_qs = local_qs.filter(
                        Q(title__icontains=q_text) | Q(authors__icontains=q_text)
                    )
            if category:
                local_qs = local_qs.filter(categories__icontains=category)
            if author:
                local_qs = local_qs.filter(authors__icontains=author)
            if year:
                local_qs = local_qs.filter(published_year__icontains=year)

            # Put reviewed books first so community discussions are always discoverable
            for b in local_qs.order_by('-review_count', '-cached_at')[:30]:
                merged[b.google_books_id] = b

        for b in live_books:
            if b.google_books_id not in merged:
                merged[b.google_books_id] = b

        books = list(merged.values())

        # Apply fine-grained filters across the merged list
        if year:
            books = [b for b in books if year in (b.published_year or '')]
        if language:
            books = [b for b in books if (b.language or '').lower() == language.lower()]
        if min_rating:
            try:
                r_val = float(min_rating)
                books = [b for b in books if b.average_rating >= r_val]
            except ValueError:
                pass

        # Sorting
        if sort_by == 'title':
            books.sort(key=lambda b: b.title.lower())
        elif sort_by == 'author':
            books.sort(key=lambda b: b.authors.lower())
        elif sort_by == 'year':
            books.sort(key=lambda b: b.published_year or '0', reverse=True)
        elif sort_by == 'rating':
            books.sort(key=lambda b: b.average_rating, reverse=True)

    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({'books': _serialize_books(books), 'next_page': page + 1})

    return render(request, 'explore.html', {
        'categories': ALL_CATEGORIES,
        'books': books,
        'has_filters': has_filters,
        'q_text': q_text,
        'selected_category': category,
        'author_filter': author,
        'year_filter': year,
        'language_filter': language,
        'rating_filter': min_rating,
        'sort_by': sort_by,
    })


@login_required
def book_detail_api(request, google_books_id):
    """Server-side proxy endpoint for the Book Modal (keeps API keys hidden & loads cached reviews/comments)."""
    book = get_or_fetch_book(google_books_id)
    if not book:
        return JsonResponse({'error': 'Book not found'}, status=404)

    user_entry = UserBook.objects.filter(user=request.user, book=book).first()
    # Implicit interest signal for the recommender
    bv, _created = BookView.objects.get_or_create(user=request.user, book=book)
    if not _created:
        bv.view_count += 1
        bv.last_viewed = timezone.now()
        bv.save(update_fields=['view_count', 'last_viewed'])

    # Match reviews across all Google Books editions of the same title & author (or ISBN-13)
    primary_author = (book.authors or '').split(',')[0].strip()
    edition_filter = Q(book=book) | (Q(book__title__iexact=book.title.strip()) & Q(book__authors__icontains=primary_author))
    if book.isbn_13:
        edition_filter |= Q(book__isbn_13=book.isbn_13)

    reviews = (
        Review.objects.filter(edition_filter, is_hidden=False)
        .select_related('user', 'book')
        .prefetch_related('comments__user', 'comments__replies__user')
        .distinct()
        .order_by('-created_at')
    )

    reviews_data = []
    for r in reviews:
        top_comments = [
            {
                'id': c.id,
                'user': c.user.full_name,
                'username': c.user.username,
                'content': c.content,
                'created_at': c.created_at.strftime('%b %d, %Y'),
                'replies': [
                    {
                        'id': rep.id,
                        'user': rep.user.full_name,
                        'username': rep.user.username,
                        'content': rep.content,
                        'created_at': rep.created_at.strftime('%b %d, %Y'),
                    }
                    for rep in c.replies.all().order_by('created_at')
                ]
            }
            for c in r.comments.filter(parent__isnull=True).order_by('created_at')
        ]
        reviews_data.append({
            'id': r.id,
            'user': r.user.full_name,
            'username': r.user.username,
            'rating': r.rating,
            'content': r.content,
            'created_at': r.created_at.strftime('%b %d, %Y'),
            'is_owner': r.user_id == request.user.id,
            'comments': top_comments,
        })

    return JsonResponse({
        'id': book.id,
        'google_books_id': book.google_books_id,
        'title': book.title,
        'authors': book.authors,
        'categories': book.categories,
        'description': book.description or 'No description available.',
        'cover_url': book.cover_url or '',
        'published_year': book.published_year or 'Unknown',
        'isbn_13': book.isbn_13 or 'N/A',
        'page_count': book.page_count,
        'average_rating': book.average_rating,
        'has_ebook': book.is_premium_ebook and bool(book.ebook_file),
        'is_premium_user': _is_user_premium(request.user),
        'shelf_status': user_entry.status if user_entry else None,
        'is_favorite': user_entry.is_favorite if user_entry else False,
        'reviews': reviews_data,
    })


# --- LIBRARY & READING TRACKING ---

@login_required
def my_library(request):
    tab = request.GET.get('status', 'CR')
    if tab == 'FAV':
        entries = UserBook.objects.filter(user=request.user, is_favorite=True).select_related('book').order_by('-updated_at')
    elif tab == 'R':
        entries = UserBook.objects.filter(user=request.user, status='R').select_related('book').order_by('-finished_at', '-updated_at')
    else:
        entries = UserBook.objects.filter(user=request.user, status=tab).select_related('book').order_by('-updated_at')

    return render(request, 'library.html', {'entries': entries, 'current_tab': tab})


@login_required
@require_POST
def add_to_library(request):
    google_id = request.POST.get('google_books_id')
    status = request.POST.get('status', 'TR')
    book = get_or_fetch_book(google_id)
    if not book:
        messages.error(request, "Could not locate book details.")
        return redirect(request.META.get('HTTP_REFERER', 'home'))

    now = timezone.now()
    entry, created = UserBook.objects.get_or_create(
        user=request.user,
        book=book,
        defaults={
            'status': status,
            'started_at': now if status in ('CR', 'R') else None,
            'finished_at': now if status == 'R' else None,
        }
    )
    if not created:
        entry.status = status
        if status == 'CR' and not entry.started_at:
            entry.started_at = now
        elif status == 'R':
            if not entry.started_at:
                entry.started_at = now
            if not entry.finished_at:
                entry.finished_at = now
        entry.save()
        messages.success(request, f"Updated '{book.title}' shelf.")
    else:
        messages.success(request, f"Added '{book.title}' to your library!")

    return redirect(request.META.get('HTTP_REFERER', 'library'))


@login_required
@require_POST
def update_library_entry(request, entry_id):
    entry = get_object_or_404(UserBook, id=entry_id, user=request.user)
    new_status = request.POST.get('status')
    toggle_fav = request.POST.get('toggle_favorite')
    current_page = request.POST.get('current_page')
    total = entry.book.page_count
    now = timezone.now()

    if new_status in ('TR', 'CR', 'R') and new_status != entry.status:
        entry.status = new_status
        if new_status == 'CR':
            if not entry.started_at:
                entry.started_at = now
            entry.finished_at = None
        elif new_status == 'R':
            if not entry.started_at:
                entry.started_at = now
            entry.finished_at = now
            if total:
                entry.current_page = total
        else:
            entry.finished_at = None

    if toggle_fav == '1':
        entry.is_favorite = not entry.is_favorite

    if current_page is not None:
        current_page = current_page.strip()
        if current_page.isdigit():
            page = int(current_page)
            if total:
                page = min(page, total)
            entry.current_page = page
            if total and page >= total and entry.status != 'R':
                if not entry.started_at:
                    entry.started_at = now
                entry.status, entry.finished_at = 'R', now
            elif page > 0 and entry.status == 'TR':
                if not entry.started_at:
                    entry.started_at = now
                entry.status = 'CR'

    entry.save()
    messages.success(request, f"Updated '{entry.book.title}'.")
    return redirect(request.META.get('HTTP_REFERER', 'library'))


@login_required
@require_POST
def remove_library_entry(request, entry_id):
    entry = get_object_or_404(UserBook, id=entry_id, user=request.user)
    title = entry.book.title
    entry.delete()
    messages.info(request, f"Removed '{title}' from your library.")
    return redirect('library')


# --- REVIEWS, COMMENTS & PUBLIC PROFILES ---

@login_required
@require_POST
def add_review(request):
    google_id = request.POST.get('google_books_id')
    content = request.POST.get('content', '').strip()
    try:
        rating = max(1, min(5, int(request.POST.get('rating', 5))))
    except ValueError:
        rating = 5

    book = get_or_fetch_book(google_id)
    if book and content:
        Review.objects.create(user=request.user, book=book, rating=rating, content=content)
        messages.success(request, "Review published!")
    else:
        messages.error(request, "Review text cannot be empty.")
    return redirect(request.META.get('HTTP_REFERER', 'home'))


@login_required
@require_POST
def edit_review(request, review_id):
    review = get_object_or_404(Review, id=review_id, user=request.user)
    content = request.POST.get('content', '').strip()
    rating_raw = request.POST.get('rating')

    if rating_raw:
        try:
            review.rating = max(1, min(5, int(rating_raw)))
        except ValueError:
            pass

    if content:
        review.content = content
        review.save()
        messages.success(request, "Review updated.")
    else:
        messages.error(request, "Review content cannot be empty.")

    return redirect('profile')


@login_required
@require_POST
def delete_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)
    if request.user.is_staff or review.user == request.user:
        if request.user.is_staff and review.user != request.user:
            author = review.user
            book_title = review.book.title
            author.violation_count += 1
            blocked_now = False
            if author.violation_count >= 3:
                author.is_blocked = True
                author.is_active = False
                author.blocked_at = author.blocked_at or timezone.now()
                author.blocked_reason = "Reached 3 community guideline strikes."
                blocked_now = True
            author.save()
            Notification.objects.create(
                recipient=author,
                message=(
                    f"Your review on '{book_title}' was removed by a moderator "
                    f"(strike {author.violation_count}/3)."
                    + (" Your account has been blocked." if blocked_now else "")
                ),
                link="/profile/",
            )
            if blocked_now:
                messages.warning(request, f"Review deleted. {author.full_name} reached 3 strikes and has been blocked.")
            else:
                messages.success(request, f"Review deleted and strike {author.violation_count}/3 added to {author.full_name}.")
        else:
            messages.success(request, "Review removed.")
        review.delete()
    return redirect(request.META.get('HTTP_REFERER', 'profile'))


@login_required
@require_POST
def report_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)
    if review.user == request.user:
        return JsonResponse({'success': False, 'error': 'You cannot report your own review.'}, status=400)

    reason = ''
    if request.content_type and 'application/json' in request.content_type:
        try:
            payload = json.loads(request.body or '{}')
            reason = str(payload.get('reason', '')).strip()
        except ValueError:
            reason = ''
    else:
        reason = request.POST.get('reason', '').strip()

    reason = reason[:255]
    if len(reason) < 3:
        return JsonResponse({'success': False, 'error': 'Please add a short note explaining why you are reporting this review.'}, status=400)

    _, created = ReviewReport.objects.get_or_create(
        review=review,
        reported_by=request.user,
        defaults={'reason': reason},
    )
    if not created:
        return JsonResponse({'success': False, 'error': 'You already reported this review.'}, status=400)

    return JsonResponse({'success': True, 'message': 'Review reported with your note. Moderators will review it shortly.'})


@login_required
@require_POST
def add_comment(request, review_id):
    review = get_object_or_404(Review, id=review_id)
    content = request.POST.get('content', '').strip()
    parent_id = request.POST.get('parent_id')
    if content:
        parent = ReviewComment.objects.filter(id=parent_id, review=review).first() if parent_id else None
        ReviewComment.objects.create(review=review, user=request.user, parent=parent, content=content)
        messages.success(request, "Comment added.")
    return redirect(request.META.get('HTTP_REFERER', 'home'))


@login_required
def _public_profile_legacy(request, username):
    if username.lower() == request.user.username.lower():
        return redirect('profile')

    profile_user = get_object_or_404(
        User,
        Q(is_approved=True) | Q(is_staff=True),
        username__iexact=username,
        is_blocked=False,
    )
    read_books = UserBook.objects.filter(user=profile_user, status='R').select_related('book').order_by('-finished_at')
    reviews = Review.objects.filter(user=profile_user, is_hidden=False).select_related('book').order_by('-created_at')
    achievements = UserAchievement.objects.filter(user=profile_user).select_related('achievement')

    return render(request, 'public_profile.html', {
        'profile_user': profile_user,
        'read_books': read_books,
        'reviews': reviews,
        'achievements': achievements,
    })


# --- PERSONAL PROFILE, STATS & NOTIFICATIONS ---

@login_required
def user_profile(request):
    p_form = PasswordChangeForm(request.user)

    if request.method == "POST":
        if 'update_profile' in request.POST:
            full_name = request.POST.get('full_name', '').strip()
            bio = request.POST.get('bio', '').strip()
            goal = request.POST.get('yearly_reading_goal', '12')
            if full_name:
                request.user.full_name = full_name
            request.user.bio = bio
            request.user.show_read_books = request.POST.get('show_read_books') == 'on'
            if goal.isdigit() and int(goal) > 0:
                request.user.yearly_reading_goal = int(goal)
            request.user.save()
            messages.success(request, "Profile updated!")
            return redirect('profile')

        elif 'toggle_achievement' in request.POST:
            ua_id = request.POST.get('ua_id')
            ua = get_object_or_404(UserAchievement, id=ua_id, user=request.user)
            ua.is_featured = not ua.is_featured
            ua.save()
            messages.success(request, f"Updated visibility for '{ua.achievement.title}'.")
            return redirect('profile')

        elif 'avatar' in request.FILES:
            request.user.avatar = request.FILES['avatar']
            request.user.save()
            messages.success(request, "Avatar updated!")
            return redirect('profile')

        elif 'change_password' in request.POST:
            p_form = PasswordChangeForm(request.user, request.POST)
            if p_form.is_valid():
                user = p_form.save()
                update_session_auth_hash(request, user)
                messages.success(request, "Password changed!")
                return redirect('profile')

    current_year = timezone.now().year
    read_entries = UserBook.objects.filter(user=request.user, status='R').select_related('book')
    read_this_year = read_entries.filter(finished_at__year=current_year).count()
    goal = request.user.yearly_reading_goal or 12
    goal_percent = min(100, int((read_this_year / goal) * 100))

    # Genre breakdown for Chart.js
    genre_counts = {}
    for entry in read_entries:
        primary_genre = (entry.book.categories or 'General').split(',')[0].strip()
        genre_counts[primary_genre] = genre_counts.get(primary_genre, 0) + 1

    # Monthly activity for Chart.js
    monthly_qs = (
        read_entries.filter(finished_at__year=current_year)
        .annotate(month=TruncMonth('finished_at'))
        .values('month')
        .annotate(count=Count('id'))
    )
    month_map = {m['month'].month: m['count'] for m in monthly_qs if m['month']}
    month_labels = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    month_data = [month_map.get(i, 0) for i in range(1, 13)]

    user_reviews = Review.objects.filter(user=request.user).select_related('book').order_by('-created_at')
    achievements = UserAchievement.objects.filter(user=request.user).select_related('achievement')
    is_premium = _is_user_premium(request.user)

    return render(request, 'profile.html', {
        'p_form': p_form,
        'read_count': read_entries.count(),
        'read_this_year': read_this_year,
        'goal_percent': goal_percent,
        'user_reviews': user_reviews,
        'achievements': achievements,
        'is_premium': is_premium,
        'subscription': getattr(request.user, 'subscription', None),
        'genre_labels': json.dumps(list(genre_counts.keys()) or ['No Books Read Yet']),
        'genre_data': json.dumps(list(genre_counts.values()) or [1]),
        'month_labels': json.dumps(month_labels),
        'month_data': json.dumps(month_data),
    })


@login_required
@require_POST
def delete_own_account(request):
    user = request.user
    if user.is_staff:
        messages.error(request, "Admin accounts cannot be self-deleted from here.")
        return redirect('profile')

    confirm_text = request.POST.get('confirm_text', '').strip().upper()
    password = request.POST.get('password', '')
    understood = request.POST.get('confirm_irreversible') == 'on'

    if not understood or confirm_text != 'DELETE':
        messages.error(request, "Please check the confirmation box and type DELETE to permanently remove your account.")
        return redirect('profile')

    if not user.check_password(password):
        messages.error(request, "Incorrect password. Your account was not deleted.")
        return redirect('profile')

    logout(request)
    _permanently_delete_user(user)
    messages.success(request, "Your account and all associated data have been permanently deleted. You can register fresh anytime with the same email.")
    return redirect('login')


@login_required
@require_POST
def mark_notifications_read(request):
    Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    return JsonResponse({'success': True})


@login_required
@require_POST
def set_theme(request):
    from .themes import THEME_MAP, can_access_premium_themes

    theme_key = ''
    if request.content_type and 'application/json' in request.content_type:
        try:
            payload = json.loads(request.body or '{}')
            theme_key = str(payload.get('theme', '')).strip().lower()
        except ValueError:
            theme_key = ''
    else:
        theme_key = request.POST.get('theme', '').strip().lower()

    theme = THEME_MAP.get(theme_key)
    if not theme:
        return JsonResponse({'success': False, 'error': 'Unknown theme.'}, status=400)

    if theme['premium'] and not can_access_premium_themes(request.user):
        return JsonResponse(
            {'success': False, 'error': 'Upgrade to ReadWell Premium to unlock this theme.'},
            status=403,
        )

    request.user.preferred_theme = theme_key
    request.user.save(update_fields=['preferred_theme'])
    return JsonResponse({
        'success': True,
        'theme': theme['key'],
        'bs_theme': theme['bs_theme'],
        'name': theme['name'],
    })


# --- AI CONCIERGE ---

@login_required
def ai_concierge(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body or '{}')
        except ValueError:
            return JsonResponse({'error': 'Invalid request.'}, status=400)
        prompt = str(data.get('prompt', '')).strip()[:500]
        history = data.get('history', [])
        if not isinstance(history, list):
            history = []
        if not prompt:
            return JsonResponse({'error': 'Please enter a message.'}, status=400)
        result = ask_ai_concierge(request.user, prompt, history=history)
        return JsonResponse(result)
    return render(request, 'ai_concierge.html')


# --- SUBSCRIPTIONS (RAZORPAY TEST MODE) & IN-BROWSER EBOOK READER ---

@login_required
def premium_plans(request):
    is_premium = _is_user_premium(request.user)
    razorpay_ready = bool(settings.RAZORPAY_KEY_ID) and 'your_key' not in settings.RAZORPAY_KEY_ID
    ebooks = Book.objects.filter(is_premium_ebook=True).exclude(ebook_file='')
    return render(request, 'premium.html', {
        'is_premium': is_premium,
        'subscription': getattr(request.user, 'subscription', None),
        'razorpay_ready': razorpay_ready,
        'ebooks': ebooks,
    })


@login_required
@require_POST
def verify_payment(request):
    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Invalid request.'}, status=400)
    order_id = data.get('razorpay_order_id', '')
    payment_id = data.get('razorpay_payment_id', '')
    signature = data.get('razorpay_signature', '')

    # The order must be the one created for THIS user's checkout, and each payment can be used once.
    if not order_id or order_id != request.session.get('rzp_order_id'):
        return JsonResponse({'success': False, 'error': 'This payment does not match your checkout.'}, status=400)
    if not payment_id or Subscription.objects.filter(razorpay_payment_id=payment_id).exists():
        return JsonResponse({'success': False, 'error': 'This payment was already used.'}, status=400)

    try:
        client = get_razorpay_client()
        client.utility.verify_payment_signature({
            'razorpay_order_id': order_id,
            'razorpay_payment_id': payment_id,
            'razorpay_signature': signature,
        })
    except Exception:
        return JsonResponse({'success': False, 'error': 'Payment signature could not be verified.'}, status=400)

    sub, _ = Subscription.objects.get_or_create(user=request.user)
    now = timezone.now()
    renewing = bool(sub.is_premium and sub.end_date and sub.end_date > now)
    base = sub.end_date if renewing else now          # renewal extends from the current expiry
    sub.is_premium = True
    sub.razorpay_order_id = order_id
    sub.razorpay_payment_id = payment_id
    if not renewing:
        sub.start_date = now
    sub.end_date = base + timedelta(days=30)
    sub.save()
    request.session.pop('rzp_order_id', None)

    Notification.objects.create(
        recipient=request.user,
        message="Premium renewed. 30 more days added." if renewing else "Welcome to ReadWell Premium! Your 30-day ebook pass is active.",
        link="/premium/",
    )
    return JsonResponse({'success': True})


@login_required
def ebook_reader(request, book_id):
    book = get_object_or_404(Book, id=book_id, is_premium_ebook=True)
    if not book.ebook_file:
        messages.error(request, "Ebook file is not available yet.")
        return redirect('premium_plans')

    if not request.user.is_staff and not _is_user_premium(request.user):
        messages.warning(request, "Upgrade to ReadWell Premium to read full ebooks in your browser.")
        return redirect('premium_plans')

    bookmark, _ = ReadingBookmark.objects.get_or_create(user=request.user, book=book)
    return render(request, 'reader.html', {'book': book, 'bookmark': bookmark})


@login_required
@require_POST
def save_bookmark(request, book_id):
    book = get_object_or_404(Book, id=book_id)
    try:
        data = json.loads(request.body or '{}')
        last_page = max(1, int(data.get('last_page', 1)))
        total_pages = max(1, int(data.get('total_pages', 1)))
        sentence = data.get('audio_sentence')
        sentence = max(0, int(sentence)) if sentence is not None else None
    except (ValueError, TypeError):
        return JsonResponse({'success': False, 'error': 'Invalid data.'}, status=400)

    bookmark, _ = ReadingBookmark.objects.get_or_create(user=request.user, book=book)
    if sentence is not None:
        bookmark.audio_sentence = sentence            # sent by the audiobook player
    elif last_page != bookmark.last_page:
        bookmark.audio_sentence = 0                   # the reader turned the page, so audio restarts at its top
    bookmark.last_page = last_page
    bookmark.total_pages = total_pages
    bookmark.save()
    return JsonResponse({'success': True, 'last_page': bookmark.last_page, 'audio_sentence': bookmark.audio_sentence})


# --- ADMIN PANEL & MODERATION ---

@login_required
def admin_panel(request):
    if not request.user.is_staff:
        return redirect('home')

    purged = purge_expired_blocked_users()
    if purged:
        messages.info(request, f"Automatically removed {purged} expired blocked account(s).")

    today = timezone.now().date()
    start_date = today - timedelta(days=13)
    daily_regs = (
        User.objects.filter(date_joined__date__gte=start_date)
        .annotate(day=TruncDay('date_joined'))
        .values('day')
        .annotate(count=Count('id'))
    )
    reg_map = {entry['day'].date(): entry['count'] for entry in daily_regs}
    reg_labels = [(start_date + timedelta(days=i)).strftime('%b %d') for i in range(14)]
    reg_data = [reg_map.get(start_date + timedelta(days=i), 0) for i in range(14)]

    top_authors = (
        UserBook.objects.values('book__authors')
        .annotate(count=Count('id'))
        .order_by('-count')[:5]
    )
    author_labels = [a['book__authors'] for a in top_authors]
    author_data = [a['count'] for a in top_authors]

    reported_reviews = (
        Review.objects.annotate(report_count=Count('reports'))
        .filter(Q(report_count__gt=0) | Q(is_hidden=True))
        .select_related('user', 'book')
        .prefetch_related('reports__reported_by')
        .order_by('-report_count', '-created_at')
    )

    non_staff = User.objects.filter(is_staff=False)
    pending_users = non_staff.filter(is_approved=False, is_blocked=False).order_by('-date_joined')
    active_users = non_staff.filter(is_approved=True, is_blocked=False).order_by('-date_joined')
    blocked_qs = (
        non_staff.filter(is_blocked=True)
        .prefetch_related('appeals')
        .order_by('-blocked_at', '-date_joined')
    )

    blocked_users = []
    for bu in blocked_qs:
        delete_on, days_left = _blocked_deadline_info(bu)
        user_appeals = list(bu.appeals.all())
        bu.delete_on = delete_on
        bu.days_left = days_left
        bu.has_pending_appeal = any(a.status == 'pending' for a in user_appeals)
        bu.latest_appeal = user_appeals[0] if user_appeals else None
        blocked_users.append(bu)

    appeals = (
        UnblockAppeal.objects.select_related('user')
        .annotate(status_order=Case(When(status='pending', then=0), default=1))
        .order_by('status_order', '-created_at')
    )
    pending_appeals_count = UnblockAppeal.objects.filter(status='pending').count()

    return render(request, 'admin_panel.html', {
        'pending_users': pending_users,
        'active_users': active_users,
        'blocked_users': blocked_users,
        'reported_reviews': reported_reviews,
        'appeals': appeals,
        'pending_appeals_count': pending_appeals_count,
        'auto_delete_days': _auto_delete_days(),
        'ebooks': Book.objects.filter(is_premium_ebook=True),
        'focus_tracks': FocusTrack.objects.all(),
        'reg_labels': json.dumps(reg_labels),
        'reg_data': json.dumps(reg_data),
        'author_labels': json.dumps(author_labels),
        'author_data': json.dumps(author_data),
    })


@login_required
@require_POST
def approve_user(request, user_id):
    if request.user.is_staff:
        u = get_object_or_404(User, id=user_id, is_staff=False)
        u.is_approved = True
        u.save()
        messages.success(request, f"Approved {u.full_name}.")
    return redirect('admin_panel')


@login_required
@require_POST
def deny_user(request, user_id):
    if request.user.is_staff:
        u = get_object_or_404(User, id=user_id, is_staff=False)
        _permanently_delete_user(u)
        messages.warning(request, "Registration request denied and removed.")
    return redirect('admin_panel')


@login_required
@require_POST
def block_user(request, user_id):
    if request.user.is_staff:
        u = get_object_or_404(User, id=user_id, is_staff=False)
        reason = request.POST.get('reason', '').strip()[:255]
        u.is_blocked = True
        u.is_active = False
        u.blocked_at = timezone.now()
        u.blocked_reason = reason or 'Blocked by moderator.'
        u.save()
        messages.success(request, f"Blocked {u.full_name}. Account will auto-delete in {_auto_delete_days()} days unless unblocked or appealed.")
    return redirect('admin_panel')


@login_required
@require_POST
def unblock_user(request, user_id):
    if request.user.is_staff:
        u = get_object_or_404(User, id=user_id, is_staff=False)
        u.is_blocked = False
        u.is_active = True
        u.blocked_at = None
        u.blocked_reason = ''
        u.violation_count = 0
        u.save()
        u.appeals.filter(status='pending').update(
            status='approved',
            admin_note='Account unblocked by admin.',
            resolved_at=timezone.now(),
        )
        Notification.objects.create(
            recipient=u,
            message="Your account has been unblocked and restored by an admin.",
            link="/",
        )
        messages.success(request, f"Unblocked {u.full_name}.")
    return redirect('admin_panel')


@login_required
@require_POST
def delete_user(request, user_id):
    if not request.user.is_staff:
        return redirect('home')
    u = get_object_or_404(User, id=user_id, is_staff=False)
    if not u.is_blocked:
        messages.error(request, f"You must block {u.full_name} first before deleting their account.")
        return redirect('admin_panel')
    name = u.full_name
    _permanently_delete_user(u)
    messages.warning(request, f"Permanently deleted blocked account '{name}' and all associated data.")
    return redirect('admin_panel')


@login_required
@require_POST
def resolve_appeal(request, appeal_id, decision):
    if not request.user.is_staff:
        return redirect('home')
    appeal = get_object_or_404(UnblockAppeal, id=appeal_id)
    admin_note = request.POST.get('admin_note', '').strip()[:255]
    u = appeal.user

    if decision == 'approve':
        u.is_blocked = False
        u.is_active = True
        u.blocked_at = None
        u.blocked_reason = ''
        u.violation_count = 0
        u.save()
        appeal.status = 'approved'
        appeal.admin_note = admin_note or 'Appeal approved and account restored.'
        appeal.resolved_at = timezone.now()
        appeal.save()
        Notification.objects.create(
            recipient=u,
            message="Your unblock appeal was approved. Welcome back!",
            link="/",
        )
        messages.success(request, f"Appeal approved — {u.full_name} is now unblocked.")
    elif decision == 'reject':
        appeal.status = 'rejected'
        appeal.admin_note = admin_note or 'Appeal reviewed; account remains blocked.'
        appeal.resolved_at = timezone.now()
        appeal.save()
        messages.warning(request, f"Appeal rejected — {u.full_name} remains blocked.")
    return redirect('admin_panel')


@login_required
@require_POST
def keep_review(request, review_id):
    if request.user.is_staff:
        review = get_object_or_404(Review, id=review_id)
        review.reports.all().delete()
        review.is_hidden = False
        review.save()
        messages.success(request, "Reports cleared and review kept visible.")
    return redirect('admin_panel')


@login_required
@require_POST
def upload_ebook(request):
    if not request.user.is_staff:
        return redirect('home')

    title = request.POST.get('title', '').strip()
    authors = request.POST.get('authors', 'Public Domain').strip()
    categories = request.POST.get('categories', 'Classic Literature').strip()
    description = request.POST.get('description', '').strip()
    pdf_file = request.FILES.get('ebook_file')
    cover_image = request.FILES.get('cover_image')

    if title and pdf_file:
        Book.objects.create(
            google_books_id=f"local-ebook-{timezone.now().timestamp()}",
            title=title,
            authors=authors,
            categories=categories,
            description=description,
            is_premium_ebook=True,
            ebook_file=pdf_file,
            cover_image=cover_image,
        )
        messages.success(request, f"Uploaded '{title}' to the Premium Ebook catalog!")
    else:
        messages.error(request, "Title and PDF file are required.")
    return redirect('admin_panel')


@login_required
@require_POST
def create_order(request):
    """Create a Razorpay test order only when the user actually clicks Upgrade / Renew."""
    if not settings.RAZORPAY_KEY_ID or 'your_key' in settings.RAZORPAY_KEY_ID:
        return JsonResponse({'error': 'Razorpay keys are not configured.'}, status=400)
    try:
        order = get_razorpay_client().order.create({'amount': 19900, 'currency': 'INR', 'payment_capture': 1})
    except Exception as e:
        print(f"[Razorpay Order Error]: {e}")
        return JsonResponse({'error': 'Could not start checkout. Please try again.'}, status=502)
    request.session['rzp_order_id'] = order['id']
    return JsonResponse({'order_id': order['id'], 'amount': order['amount'], 'key': settings.RAZORPAY_KEY_ID})


@login_required
def protected_ebook(request, filename):
    """Serve ebook PDFs only to premium members or staff (replaces the public /media/ebooks/ URL)."""
    if not (request.user.is_staff or _is_user_premium(request.user)):
        return HttpResponseForbidden("Premium membership required to read this ebook.")
    base = (Path(settings.MEDIA_ROOT) / 'ebooks').resolve()
    target = (base / filename).resolve()
    if base not in target.parents or not target.is_file():
        raise Http404("Ebook not found")
    response = FileResponse(open(target, 'rb'), content_type='application/pdf')
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
def focus_tracks(request):
    """Track list for the reader/listener Focus sound menu (Premium & staff only)."""
    if not (request.user.is_staff or _is_user_premium(request.user)):
        return HttpResponseForbidden('Premium required.')
    tracks = []
    for t in FocusTrack.objects.all():
        name = t.audio.name or ''
        rel = name.split('focus/', 1)[1] if 'focus/' in name else name.rsplit('/', 1)[-1]
        tracks.append({
            'id': t.id,
            'name': t.name,
            'url': reverse('protected_focus', args=[rel]),
        })
    return JsonResponse({'tracks': tracks})


@login_required
def protected_focus(request, filename):
    """Serve Focus MP3 tracks only to Premium members and staff."""
    if not (request.user.is_staff or _is_user_premium(request.user)):
        return HttpResponseForbidden('Premium required.')
    if '..' in filename or filename.startswith('/'):
        raise Http404('Invalid track path')
    track = FocusTrack.objects.filter(Q(audio=f'focus/{filename}') | Q(audio__endswith=f'/{filename}')).first()
    if not track:
        raise Http404('Track not found')
    try:
        resp = FileResponse(track.audio.open('rb'), content_type='audio/mpeg')
        resp['X-Content-Type-Options'] = 'nosniff'
        resp['Accept-Ranges'] = 'none'
        return resp
    except FileNotFoundError:
        raise Http404('Track file is missing')


def _validate_mp3_upload(f):
    """Validate an uploaded MP3 file and return (ok, error_message)."""
    data = f.read(65536)
    f.seek(0)
    if not data:
        return False, "The uploaded file is empty."
    if data[:4] == b'RIFF':
        return False, "This is a WAV file renamed to .mp3. Please convert it to a real MP3."
    if data[:4] == b'OggS':
        return False, "This is an OGG file renamed to .mp3. Please convert it to a real MP3."
    if data[:4] == b'fLaC':
        return False, "This is a FLAC file renamed to .mp3. Please convert it to a real MP3."
    if data[4:8] == b'ftyp':
        return False, "This is an M4A/MP4 file renamed to .mp3. Please convert it to a real MP3."
    if data[:3] == b'ID3':
        return True, ''
    # Some encoders leave leading null/padding bytes before the first MPEG audio frame.
    i = 0
    end = len(data) - 3
    while i < end:
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            version_bits = (data[i + 1] >> 3) & 0x03
            layer_bits = (data[i + 1] >> 1) & 0x03
            if version_bits != 1 and layer_bits != 0:
                return True, ''
        i += 1
    return False, "This file doesn't appear to be a valid MP3 audio file."


@login_required
@require_POST
def upload_focus(request):
    if not request.user.is_staff:
        return redirect('home')
    name = request.POST.get('name', '').strip()[:60]
    f = request.FILES.get('audio')
    if not name:
        messages.error(request, "Please enter a track name.")
        return redirect('admin_panel')
    if not f:
        messages.error(request, "Please choose an MP3 file to upload.")
        return redirect('admin_panel')
    if not f.name.lower().endswith('.mp3'):
        ext = Path(f.name).suffix or '(no extension)'
        messages.error(request, f"Only .mp3 files are allowed (you selected {ext}).")
        return redirect('admin_panel')
    if f.size > 10 * 1024 * 1024:
        mb = f.size / (1024 * 1024)
        messages.error(request, f"File is too large ({mb:.1f} MB). Maximum allowed size is 10 MB.")
        return redirect('admin_panel')

    valid, err = _validate_mp3_upload(f)
    if not valid:
        messages.error(request, err)
        return redirect('admin_panel')

    try:
        FocusTrack.objects.create(name=name, audio=f)
        messages.success(request, f"Added focus track '{name}'.")
    except Exception as exc:
        print(f"[FocusTrack Upload Error]: {exc}")
        messages.error(request, f"Upload failed on the server: {exc}")
    return redirect('admin_panel')


@login_required
@require_POST
def delete_focus(request, track_id):
    if not request.user.is_staff:
        return redirect('home')
    track = get_object_or_404(FocusTrack, id=track_id)
    try:
        track.audio.delete(save=False)
    except Exception:
        pass
    track.delete()
    messages.success(request, "Focus track deleted.")
    return redirect('admin_panel')


@login_required
def ebook_listen(request, book_id):
    book = get_object_or_404(Book, id=book_id, is_premium_ebook=True)
    if not book.ebook_file:
        messages.error(request, "Ebook file is not available yet.")
        return redirect('premium_plans')
    if not request.user.is_staff and not _is_user_premium(request.user):
        messages.warning(request, "Upgrade to ReadWell Premium to listen to ebooks.")
        return redirect('premium_plans')
    bookmark, _ = ReadingBookmark.objects.get_or_create(user=request.user, book=book)
    return render(request, 'listen.html', {'book': book, 'bookmark': bookmark})


@login_required
def dictionary_lookup(request):
    """Look up one word on the free dictionaryapi.dev service (cached, so repeats cost nothing)."""
    word = request.GET.get('word', '').strip().lower().strip("'-")
    if not re.fullmatch(r"[a-z][a-z'-]{0,39}", word):
        return JsonResponse({'found': False, 'error': 'Select a single word.'}, status=400)

    cached = cache.get(f'dict:{word}')
    if cached is not None:
        return JsonResponse(cached)

    # Try the word itself, then simple stems (walking -> walk, boxes -> box) only if the exact word is missing.
    candidates = [word]
    for suffix, extra in (('ing', ''), ('ing', 'e'), ('ed', ''), ('ed', 'e'), ('es', ''), ('s', '')):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            candidates.append(word[:-len(suffix)] + extra)

    for cand in candidates[:4]:
        url = 'https://api.dictionaryapi.dev/api/v2/entries/en/' + urllib.parse.quote(cand)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'ReadWell/1.0'})
            with urllib.request.urlopen(req, timeout=6) as r:
                entry = json.load(r)[0]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            return JsonResponse({'found': False, 'word': word, 'error': 'The dictionary is busy. Try again in a moment.'}, status=502)
        except Exception:
            return JsonResponse({'found': False, 'word': word, 'error': 'Could not reach the dictionary.'}, status=502)

        phonetics = entry.get('phonetics', [])
        audio = next((p['audio'] for p in phonetics if p.get('audio', '').startswith('https://')), '')
        phonetic = entry.get('phonetic') or next((p['text'] for p in phonetics if p.get('text')), '')
        meanings = []
        for m in entry.get('meanings', [])[:3]:
            defs = [{'definition': d.get('definition', ''), 'example': d.get('example', '')}
                    for d in m.get('definitions', [])[:2] if d.get('definition')]
            if defs:
                meanings.append({'pos': m.get('partOfSpeech', ''), 'definitions': defs})
        if meanings:
            result = {'found': True, 'word': entry.get('word', cand), 'phonetic': phonetic, 'audio': audio, 'meanings': meanings}
            cache.set(f'dict:{word}', result, 60 * 60 * 24 * 7)
            return JsonResponse(result)

    result = {'found': False, 'word': word}
    cache.set(f'dict:{word}', result, 60 * 60 * 24)
    return JsonResponse(result)


CHAT_HISTORY_SEND = 10    # past messages sent to the model as context
CHAT_HISTORY_SHOW = 50    # past messages shown when the widget opens
CHAT_HISTORY_KEEP = 200   # stored messages per owner (oldest pruned)


def _chat_owner(request):
    """Filter kwargs / create kwargs identifying whose chat history this is."""
    if request.user.is_authenticated:
        return {'user': request.user}
    if not request.session.session_key:
        request.session.create()
    return {'user': None, 'session_key': request.session.session_key}


def chatbot_history(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Invalid request method'}, status=405)
    qs = ChatMessage.objects.filter(**_chat_owner(request)).order_by('-created_at', '-id')[:CHAT_HISTORY_SHOW]
    messages_out = [{'role': m.role, 'content': m.content} for m in reversed(list(qs))]
    return JsonResponse({'messages': messages_out})


@require_POST
def chatbot_clear(request):
    ChatMessage.objects.filter(**_chat_owner(request)).delete()
    return JsonResponse({'ok': True})


def chatbot(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            user_message = data.get('message', '').strip()
            book_title = data.get('book_title', '').strip()
            context = data.get('context', '').strip()[:2000]  # capped for speed

            if not user_message:
                return JsonResponse({"response": "Please type a message."})

            system_prompt = (
                "You are ReadWell's friendly literary assistant. "
                "Chat naturally, keep answers concise, and only recommend books when the user asks."
            )
            if context:
                system_prompt += (
                    f"\n\nThe user is currently reading \"{book_title or 'an ebook'}\". "
                    f"Here is the text from the page they are currently viewing:\n"
                    f"\"\"\"\n{context}\n\"\"\"\n"
                    "Use this page text to give clear summaries, explain meanings, or answer doubts."
                )
                max_tokens = 600
            else:
                max_tokens = 300

            owner = _chat_owner(request)
            recent = list(ChatMessage.objects.filter(**owner).order_by('-created_at', '-id')[:CHAT_HISTORY_SEND])
            history = [{"role": m.role, "content": m.content} for m in reversed(recent)]

            payload = {
                "model": settings.GROQ_MODEL2,
                "messages": (
                    [{"role": "system", "content": system_prompt}]
                    + history
                    + [{"role": "user", "content": user_message}]
                ),
                "reasoning_effort": "low",
                "include_reasoning": False,
                "temperature": 0.5,
                "max_tokens": max_tokens
            }

            headers = {
                "Authorization": f"Bearer {settings.GROQ_API_KEY2}",
                "Content-Type": "application/json"
            }

            resp = requests.post(settings.GROQ_API_URL2, headers=headers, json=payload, timeout=45)
            resp.raise_for_status()
            resp_json = resp.json()

            if "error" in resp_json:
                error_msg = resp_json["error"].get("message", str(resp_json["error"]))
                return JsonResponse({"response": "The chat service is busy right now. Please try again."})

            reply = resp_json["choices"][0]["message"]["content"].strip()

            # Save this exchange (only successful ones) and prune old messages
            ChatMessage.objects.create(role='user', content=user_message[:4000], **owner)
            ChatMessage.objects.create(role='assistant', content=reply[:8000], **owner)
            keep_ids = list(ChatMessage.objects.filter(**owner)
                            .order_by('-created_at', '-id').values_list('id', flat=True)[:CHAT_HISTORY_KEEP])
            ChatMessage.objects.filter(**owner).exclude(id__in=keep_ids).delete()

            return JsonResponse({"response": reply})

        except requests.Timeout:
            return JsonResponse({"response": "Request timed out. Please try again."})
        except requests.HTTPError as e:
            return JsonResponse({"response": "The chat service is not responding. Please try again later."}, status=502)
        except Exception as e:
            return JsonResponse({"response": "Sorry, something went wrong. Please try again."})

    return JsonResponse({'response': 'Invalid request method'}, status=405)


# ===================== Recommendations (added) =====================

@login_required
def recommendations_fragment(request):
    """Re-renders just the recommendation block (Shuffle / after the catalogue is expanded)."""
    recs = build_home_recommendations(request.user, refresh=request.GET.get('refresh') == '1')
    html = render_to_string('_recommendations.html', {'recs': recs}, request=request)
    return HttpResponse(html)


@login_required
@require_POST
def recommendations_expand(request):
    """Quietly pulls a few books matching the reader's taste from Google Books into the catalogue."""
    try:
        added = expand_pool(request.user)
    except Exception as exc:
        print(f"[Recommender expand failed]: {exc}")
        added = 0
    return JsonResponse({'added': added})


@login_required
@require_POST
def recommendations_hide(request):
    """'Not interested' - never show this book again and steer away from similar ones."""
    try:
        data = json.loads(request.body or '{}')
        book = Book.objects.filter(id=int(data.get('book_id'))).first()
    except (ValueError, TypeError):
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    if not book:
        return JsonResponse({'error': 'Book not found.'}, status=404)
    HiddenRecommendation.objects.get_or_create(user=request.user, book=book)
    invalidate_recs(request.user.id)
    return JsonResponse({'ok': True})


@login_required
def public_profile(request, username):
    if username.lower() == request.user.username.lower():
        return redirect('profile')

    profile_user = get_object_or_404(
        User,
        Q(is_approved=True) | Q(is_staff=True),
        username__iexact=username,
        is_blocked=False,
    )
    is_self = profile_user.id == request.user.id
    # Privacy: the read list is only shown if the reader allowed it (or it's your own profile)
    can_see_reads = is_self or profile_user.show_read_books

    reviews = Review.objects.filter(user=profile_user, is_hidden=False).select_related('book').order_by('-created_at')
    achievements = UserAchievement.objects.filter(user=profile_user, is_featured=True).select_related('achievement')
    is_premium = _is_user_premium(profile_user)

    read_books = UserBook.objects.none()
    favorites, compat, shelf_picks = [], None, []
    if can_see_reads:
        read_books = UserBook.objects.filter(user=profile_user, status='R').select_related('book').order_by('-finished_at')
        favorites = [ub.book for ub in read_books.filter(is_favorite=True)[:6]]
        if not is_self:
            try:
                compat = reader_compatibility(request.user, profile_user)
                shelf_picks = picks_from_reader_shelf(request.user, profile_user)
            except Exception as exc:
                print(f"[Profile compatibility failed]: {exc}")

    return render(request, 'public_profile.html', {
        'profile_user': profile_user,
        'is_self': is_self,
        'can_see_reads': can_see_reads,
        'read_books': read_books,
        'read_count': read_books.count() if can_see_reads else None,
        'is_following': Follow.objects.filter(follower=request.user, following=profile_user).exists(),
        'follower_count': Follow.objects.filter(following=profile_user).count(),
        'following_count': Follow.objects.filter(follower=profile_user).count(),
        'favorites': favorites,
        'compat': compat,
        'shelf_picks': shelf_picks,
        'reviews': reviews,
        'achievements': achievements,
        'is_premium': is_premium,
    })


# ===================== Readers + Follow (added) =====================
from .models import Follow


def _visible_readers(request):
    return User.objects.filter(Q(is_approved=True) | Q(is_staff=True), is_blocked=False).exclude(id=request.user.id)


def _with_review_counts(qs):
    return qs.annotate(review_count=Count('reviews', filter=Q(reviews__is_hidden=False), distinct=True))


@login_required
def readers(request):
    """Search readers by name/username; without a query show similar-taste and active readers."""
    q = (request.GET.get('q') or '').strip()[:60]
    visible = _visible_readers(request)
    with_counts = _with_review_counts(visible)

    results, active, similar = [], [], []
    if q:
        results = list(with_counts.filter(Q(full_name__icontains=q) | Q(username__icontains=q))
                       .order_by('-review_count', 'full_name')[:40])
    else:
        active = list(with_counts.filter(review_count__gt=0).order_by('-review_count', '-date_joined')[:12])

        # Taste matches use only readers who chose to share what they've read.
        cache_key = f'rw_similar_readers:{request.user.id}'
        cached = cache.get(cache_key)
        if cached is None:
            cached = []
            for u in visible.filter(show_read_books=True).order_by('-last_login')[:30]:
                try:
                    c = reader_compatibility(request.user, u)
                except Exception:
                    c = None
                if c and c['score'] >= 30 and (c['shared_count'] or c['shared_genres']):
                    cached.append({'user_id': u.id, 'score': c['score'],
                                   'shared_count': c['shared_count'], 'shared_genres': c['shared_genres']})
            cached = sorted(cached, key=lambda x: -x['score'])[:8]
            cache.set(cache_key, cached, 600)
        by_id = visible.in_bulk([x['user_id'] for x in cached])
        similar = [dict(x, user=by_id[x['user_id']]) for x in cached if x['user_id'] in by_id]

    following_ids = set(Follow.objects.filter(follower=request.user).values_list('following_id', flat=True))
    return render(request, 'readers.html', {'q': q, 'results': results, 'active': active,
                                            'similar': similar, 'following_ids': following_ids})


@login_required
@require_POST
def toggle_follow(request, username):
    target = get_object_or_404(User, Q(is_approved=True) | Q(is_staff=True), username__iexact=username, is_blocked=False)
    if target.id == request.user.id:
        return JsonResponse({'error': "You can't follow yourself."}, status=400)
    link, created = Follow.objects.get_or_create(follower=request.user, following=target)
    if created:
        msg = f"{request.user.full_name} started following you."
        recent = timezone.now() - timedelta(hours=24)
        if not Notification.objects.filter(recipient=target, message=msg, created_at__gte=recent).exists():
            Notification.objects.create(recipient=target, message=msg,
                                        link=reverse('public_profile', args=[request.user.username]))
        following = True
    else:
        link.delete()
        following = False
    return JsonResponse({'following': following, 'followers': Follow.objects.filter(following=target).count()})


@login_required
def following_feed(request):
    ok = Q(following__is_approved=True) | Q(following__is_staff=True)
    follows = list(Follow.objects.filter(ok, follower=request.user, following__is_blocked=False)
                   .select_related('following').order_by('-created_at'))
    followees = {f.following_id: f.following for f in follows}
    ids = list(followees)

    events = []
    if ids:
        for rv in (Review.objects.filter(user_id__in=ids, is_hidden=False)
                   .select_related('book', 'user').order_by('-created_at')[:40]):
            events.append({'when': rv.created_at, 'kind': 'review', 'user': rv.user, 'book': rv.book,
                           'rating': rv.rating, 'text': rv.content})
        sharers = [uid for uid, u in followees.items() if u.show_read_books]
        if sharers:   # privacy: finished books only from readers who share their read list
            for ub in (UserBook.objects.filter(user_id__in=sharers, status='R')
                       .select_related('book', 'user').order_by('-updated_at')[:40]):
                events.append({'when': ub.finished_at or ub.updated_at, 'kind': 'finished',
                               'user': ub.user, 'book': ub.book})
        for ua in (UserAchievement.objects.filter(user_id__in=ids, is_featured=True)
                   .select_related('achievement', 'user').order_by('-unlocked_at')[:20]):
            events.append({'when': ua.unlocked_at, 'kind': 'badge', 'user': ua.user, 'book': None,
                           'icon': ua.achievement.icon, 'title': ua.achievement.title})
        events.sort(key=lambda e: e['when'], reverse=True)

    following_users = list(_with_review_counts(User.objects.filter(id__in=ids)))
    order = {uid: i for i, uid in enumerate(ids)}
    following_users.sort(key=lambda u: order.get(u.id, 0))
    followers = list(_with_review_counts(User.objects.filter(
        id__in=Follow.objects.filter(following=request.user).values('follower_id'), is_blocked=False)))
    return render(request, 'following.html', {
        'events': events[:60], 'following': following_users, 'followers': followers,
        'following_ids': set(ids),
    })
