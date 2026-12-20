import re
import json
import requests
import razorpay
from django.conf import settings
from django.db.models import Q
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from google import genai
from .models import Book, UserBook, SearchLog, Review, BookView, HiddenRecommendation

GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"


def _redact(err):
    """Hide API keys that appear inside exception text (e.g. ...&key=AIza...)."""
    return re.sub(r'(key=|Bearer\s+)[^&\s\'")]+', r'\1***', str(err))


def _parse_and_cache_volume(item):
    """Extract metadata from a Google Books JSON item and upsert into local SQLite Book table."""
    vol = item.get('volumeInfo', {})
    google_id = item.get('id')
    if not google_id:
        return None

    # Extract ISBN-13 if present
    isbn_13 = None
    for ident in vol.get('industryIdentifiers', []):
        if ident.get('type') == 'ISBN_13':
            isbn_13 = ident.get('identifier')
            break

    # Clean cover URL (upgrade http to https)
    image_links = vol.get('imageLinks', {})
    cover = image_links.get('thumbnail') or image_links.get('smallThumbnail') or ''
    if cover.startswith('http://'):
        cover = cover.replace('http://', 'https://', 1)

    authors = ', '.join(vol.get('authors', [])) or 'Unknown Author'
    categories = ', '.join(vol.get('categories', [])) or 'General'
    pub_date = vol.get('publishedDate', '')
    pub_year = pub_date[:4] if pub_date else ''

    book, _ = Book.objects.update_or_create(
        google_books_id=google_id,
        defaults={
            'isbn_13': isbn_13,
            'title': (vol.get('title') or 'Untitled')[:255],
            'authors': authors[:255],
            'categories': categories[:255],
            'description': vol.get('description', ''),
            'cover_url': cover,
            'published_year': pub_year[:10],
            'language': vol.get('language', 'en')[:10],
            'page_count': vol.get('pageCount') or 0,
            'average_rating': float(vol.get('averageRating') or 0.0),
        }
    )
    return book


def search_and_cache_books(query, max_results=20, start_index=0):
    """Query Google Books API, cache results in SQLite, and fall back to local DB if offline/rate-limited."""
    params = {
        'q': query,
        'maxResults': min(max_results, 40),
        'startIndex': start_index,
        'printType': 'books',
    }
    if settings.GOOGLE_BOOKS_API_KEY and 'your_google' not in settings.GOOGLE_BOOKS_API_KEY:
        params['key'] = settings.GOOGLE_BOOKS_API_KEY

    books = []
    try:
        res = requests.get(GOOGLE_BOOKS_URL, params=params, timeout=6)
        if res.status_code == 200:
            for item in res.json().get('items', []):
                book_obj = _parse_and_cache_volume(item)
                if book_obj:
                    books.append(book_obj)
            if books:
                return books
    except Exception as e:
        print(f"[Google Books API Fallback]: {_redact(e)}")

    # Fallback to local cached SQLite books if API fails or hits free-tier quota
    clean_q = query.replace('subject:', '').replace('isbn:', '').strip()
    return list(
        Book.objects.filter(
            Q(title__icontains=clean_q) |
            Q(authors__icontains=clean_q) |
            Q(categories__icontains=clean_q) |
            Q(isbn_13__icontains=clean_q)
        ).order_by('-cached_at')[start_index:start_index + max_results]
    )


def get_or_fetch_book(google_books_id):
    """Return book from SQLite cache or fetch single volume from Google Books API."""
    book = Book.objects.filter(google_books_id=google_books_id).first()
    if book and book.description:
        return book

    params = {}
    if settings.GOOGLE_BOOKS_API_KEY and 'your_google' not in settings.GOOGLE_BOOKS_API_KEY:
        params['key'] = settings.GOOGLE_BOOKS_API_KEY

    try:
        res = requests.get(f"{GOOGLE_BOOKS_URL}/{google_books_id}", params=params, timeout=6)
        if res.status_code == 200:
            return _parse_and_cache_volume(res.json())
    except Exception as e:
        print(f"[Single Book Fetch Error]: {_redact(e)}")
    return book


def get_recommended_books(user, limit=12):
    """Content-Based TF-IDF + Cosine Similarity Recommender using user shelves & search logs."""
    all_books = list(Book.objects.all())
    if len(all_books) < 4:
        return all_books[:limit]

    user_entries = UserBook.objects.filter(user=user).select_related('book')
    interacted_ids = {ub.book_id for ub in user_entries}

    # Build user taste profile from Read/Favorites/Currently Reading + recent searches
    taste_tokens = []
    for ub in user_entries:
        weight = 3 if ub.is_favorite else (2 if ub.status == 'R' else 1)
        snippet = f"{ub.book.categories} {ub.book.authors} {ub.book.title} " * weight
        taste_tokens.append(snippet)

    recent_searches = SearchLog.objects.filter(user=user).order_by('-searched_at')[:10]
    for log in recent_searches:
        taste_tokens.append(f"{log.query} " * 2)

    if not taste_tokens:
        return list(Book.objects.order_by('-average_rating', '-cached_at')[:limit])

    user_profile_doc = " ".join(taste_tokens)
    corpus = [user_profile_doc] + [
        f"{b.title} {b.authors} {b.categories} {b.description[:400]}" for b in all_books
    ]

    try:
        vectorizer = TfidfVectorizer(stop_words='english', max_features=1500)
        tfidf_matrix = vectorizer.fit_transform(corpus)
        similarities = cosine_similarity(tfidf_matrix[0:1], tfidf_matrix[1:]).flatten()

        scored_books = []
        for idx, book in enumerate(all_books):
            if book.id not in interacted_ids:
                scored_books.append((similarities[idx], book))

        scored_books.sort(key=lambda x: x[0], reverse=True)
        return [b for _, b in scored_books[:limit]]
    except Exception as e:
        print(f"[Recommender Fallback]: {_redact(e)}")
        return list(Book.objects.exclude(id__in=interacted_ids).order_by('-average_rating')[:limit])


def _build_user_taste_context(user):
    """Build a concise snapshot of the user's reading taste from shelves, reviews, views, and hidden recs."""
    entries = list(UserBook.objects.filter(user=user).select_related('book'))
    favs = [ub.book for ub in entries if ub.is_favorite][:5]
    reading = [ub.book for ub in entries if ub.status == 'CR'][:5]
    read = [ub.book for ub in entries if ub.status == 'R'][:8]

    # Top genres from finished/current/favorite books
    genre_counts = {}
    for ub in entries:
        if ub.status in ('R', 'CR') or ub.is_favorite:
            for g in (ub.book.categories or '').split(','):
                g = g.strip()
                if g and g.lower() != 'general':
                    genre_counts[g] = genre_counts.get(g, 0) + (2 if ub.is_favorite else 1)
    top_genres = [g for g, _ in sorted(genre_counts.items(), key=lambda x: x[1], reverse=True)[:5]]

    # High-rated reviews (4-5 stars)
    loved_reviews = list(
        Review.objects.filter(user=user, rating__gte=4)
        .select_related('book')
        .order_by('-rating', '-created_at')[:5]
    )

    # Implicit interest: recently viewed books
    viewed = list(
        BookView.objects.filter(user=user)
        .select_related('book')
        .order_by('-last_viewed')[:5]
    )

    # Explicit dislikes: never recommend these
    hidden = list(
        HiddenRecommendation.objects.filter(user=user)
        .select_related('book')
        .values_list('book__title', flat=True)[:10]
    )

    def _fmt(books):
        return ", ".join([f"{b.title} by {b.authors}" for b in books]) or "None yet"

    return (
        f"Reader name: {user.full_name}\n"
        f"Favorite books: {_fmt(favs)}\n"
        f"Currently reading: {_fmt(reading)}\n"
        f"Recently finished: {_fmt(read)}\n"
        f"Top genres: {', '.join(top_genres) or 'Not established yet'}\n"
        f"Highly rated reviews (4-5★): {', '.join([f'{r.book.title} ({r.rating}★)' for r in loved_reviews]) or 'None yet'}\n"
        f"Recently browsed: {', '.join([v.book.title for v in viewed]) or 'None yet'}\n"
        f"Do NOT recommend (already read/hidden): {', '.join(list(hidden) + [b.title for b in read]) or 'None'}"
    )

def _find_best_book_match(title, author=""):
    """Fetch multiple editions from Google Books and pick the cleanest, real edition."""
    q = f'intitle:"{title}" inauthor:"{author}"' if author else f'intitle:"{title}"'
    candidates = search_and_cache_books(q, max_results=8)
    if not candidates:
        candidates = search_and_cache_books(f"{title} {author}".strip(), max_results=8)
    if not candidates:
        return None

    t_low = title.strip().lower()
    a_low = author.strip().lower()

    def _score(b):
        bt = (b.title or '').strip().lower()
        ba = (b.authors or '').strip().lower()
        score = 0
        if bt == t_low:
            score += 50
        elif t_low in bt:
            score += 25
        if a_low and a_low in ba:
            score += 30
        if b.cover_url:
            score += 15
        if b.description:
            score += 10
        if b.page_count and b.page_count > 50:
            score += 5
        if b.average_rating:
            score += b.average_rating * 2
        # Penalize study guides, summaries, workbooks
        for bad in ('summary', 'study guide', 'sparknotes', 'workbook', 'analysis'):
            if bad in bt and bad not in t_low:
                score -= 40
        return score

    candidates.sort(key=_score, reverse=True)
    return candidates[0]


def ask_ai_concierge(user, user_prompt, history=None):
    """Conversational Gemini AI Concierge aware of the user's reading taste.
    Only returns book recommendation cards when the user actually asks for books."""
    api_key = (settings.GEMINI_API_KEY or '').strip()
    if not api_key or 'your_gemini' in api_key:
        return {
            'reply': "Gemini API key is missing in `.env`. Add your Google AI Studio key to `.env` and restart the server.",
            'books': []
        }

    taste_context = _build_user_taste_context(user)

    system_instruction = (
        "You are ReadWell's warm, witty, conversational literary companion — like a well-read friend who knows the user's bookshelf.\n"
        "RULES:\n"
        "1. Chat naturally! If the user says hi, greets you, asks how you are, or makes casual small talk without asking for a book, "
        "reply warmly in plain prose and return an EMPTY list [] for \"recommendations\".\n"
        "2. Populate \"recommendations\" (1 to 3 real, well-known books) whenever:\n"
        "   - The user asks for book suggestions, recommendations, or a mood/genre/plot to read.\n"
        "   - The user asks to get, open, read, or find a specific book (including follow-ups like 'give me that book', 'show me the book', 'I want to read it', 'add it to my shelf'). "
        "In that case, immediately return that exact book in \"recommendations\" — do NOT ask clarifying questions like 'do you want a copy or a recommendation?'.\n"
        "3. Use the reader's taste profile below to personalize your chat and tailor recommendations — never recommend books on their "
        "'Do NOT recommend' list (unless they specifically ask for that exact book).\n"
        "4. Return ONLY a valid JSON object with keys:\n"
        '   "reply": string (natural, friendly response; keep it concise and human)\n'
        '   "recommendations": list of objects, each with "title" and "author" (EMPTY list [] only for casual chat/greetings!)'
    )

    # Include recent turns so the concierge remembers the conversation
    history = history or []
    convo_lines = []
    for turn in history[-8:]:
        role = "User" if turn.get('role') == 'user' else "Assistant"
        content = str(turn.get('content', '')).strip()
        if content:
            convo_lines.append(f"{role}: {content}")
    convo_text = "\n".join(convo_lines)

    full_prompt = (
        f"[Reader Taste Profile]\n{taste_context}\n\n"
        f"{f'[Recent Conversation]\n{convo_text}\n\n' if convo_text else ''}"
        f"User: {user_prompt}"
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=full_prompt,
            config={
                'system_instruction': system_instruction,
                'response_mime_type': 'application/json',
                'temperature': 0.75,
            }
        )

        parsed = json.loads(response.text)
        matched_books = []
        for rec in (parsed.get('recommendations') or [])[:3]:
            title = rec.get('title', '').strip()
            author = rec.get('author', '').strip()
            if not title:
                continue
            best = _find_best_book_match(title, author)
            if best:
                matched_books.append({
                    'google_books_id': best.google_books_id,
                    'title': best.title,
                    'authors': best.authors,
                    'cover_url': best.cover_url or '',
                })

        return {
            'reply': parsed.get('reply', "Hey! What's on your mind today?"),
            'books': matched_books
        }
    except Exception as e:
        print(f"[Gemini API Error]: {_redact(e)}")
        return {
            'reply': "The assistant is having trouble right now. Please try again in a moment.",
            'books': []
        }


def get_razorpay_client():
    return razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))