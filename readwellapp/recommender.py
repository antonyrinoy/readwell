"""
ReadWell recommendation engine
==============================

A hybrid recommender that learns from everything a reader does:

  * read / currently-reading / to-read shelves and favourites
  * the star rating they gave in a review
  * what they searched for (recent searches count more)
  * which books they opened (implicit interest)
  * "Not interested" feedback (hard exclusion + a push away from similar books)

Signals are combined by five scorers, each normalised to 0..1:

  content   TF-IDF similarity between the reader's taste vector and each book
  crowd     collaborative filtering: readers with a similar library liked this
  author    authors the reader keeps coming back to
  genre     share of the reader's taste that falls in the book's genres
  quality   smoothed community + Google rating, plus on-platform buzz

The final list is re-ranked with MMR so it is varied (not ten near-duplicates),
and every pick carries human-readable reasons ("Because you loved ...").
"""
import math
import random
import re
from collections import Counter, defaultdict
from datetime import date

import numpy as np
from django.core.cache import cache
from django.db.models import Avg, Count
from django.utils import timezone
from sklearn.feature_extraction.text import TfidfVectorizer

from .models import (
    Book, BookView, HiddenRecommendation, Review, SearchLog, UserBook,
)

# ---------------------------------------------------------------- tunables
CACHE_SECONDS = 60 * 10
EXPAND_LOCK_SECONDS = 60 * 20
MAX_POOL = 3000                    # catalogue books considered per run
HALF_LIFE_SHELF_DAYS = 240         # how fast shelf/review signals fade
HALF_LIFE_SEARCH_DAYS = 21         # searches fade much faster
HALF_LIFE_VIEW_DAYS = 30
MIN_SIGNALS_FOR_PERSONAL = 1       # below this the reader gets "popular" picks

WEIGHTS = {'content': 0.46, 'crowd': 0.22, 'author': 0.09, 'genre': 0.11, 'quality': 0.12}


def cache_key(user_id):
    return f'rw_recs:{user_id}'


def invalidate(user_id):
    cache.delete(cache_key(user_id))


# ---------------------------------------------------------------- helpers
def _norm(text):
    return re.sub(r'[^a-z0-9]+', ' ', (text or '').lower()).strip()


def book_key(book):
    """Identity of a *work* — the same title/author across different editions collapses to one key."""
    first_author = (book.authors or '').split(',')[0]
    return f"{_norm(book.title)}|{_norm(first_author)}"


def _primary_author(book):
    return _norm((book.authors or '').split(',')[0])


def _categories(book):
    raw = re.split(r'[,/&]', book.categories or '')
    cats = [c.strip() for c in raw if c.strip()]
    return [c for c in cats if c.lower() not in ('general', 'unknown')] or []


def _decay(when, half_life_days):
    if not when:
        return 1.0
    days = max(0.0, (timezone.now() - when).total_seconds() / 86400.0)
    return 0.5 ** (days / half_life_days)


def _doc(book):
    cats = ' '.join(_categories(book))
    return (f"{book.title} {book.title} {book.authors} {book.authors} "
            f"{cats} {cats} {cats} {(book.description or '')[:600]}")


def _minmax(arr):
    arr = np.asarray(arr, dtype=float)
    if arr.size == 0:
        return arr
    lo, hi = float(arr.min()), float(arr.max())
    if hi - lo < 1e-9:
        return np.zeros_like(arr)
    return (arr - lo) / (hi - lo)


# ---------------------------------------------------------------- signals
class Signals:
    """Everything we know about one reader, collapsed to *works* (not editions)."""

    def __init__(self):
        self.strength = {}          # work key -> float (positive = liked, negative = disliked)
        self.book_for_key = {}      # work key -> a representative Book
        self.kind = {}              # work key -> 'loved' | 'read' | 'reading' | 'wishlist' | 'viewed'
        self.exclude_keys = set()   # works never to recommend again (owned/seen/hidden)
        self.exclude_ids = set()
        self.searches = []          # [(query, weight)]
        self.hidden_keys = set()
        self.count = 0              # how many signals we have (drives the "unlock" meter)
        self.n_read = self.n_reviewed = self.n_searches = self.n_hidden = 0


def collect_signals(user):
    sig = Signals()
    now = timezone.now()

    def add(book, delta, kind=None, exclude=True):
        key = book_key(book)
        sig.strength[key] = sig.strength.get(key, 0.0) + delta
        sig.book_for_key.setdefault(key, book)
        if kind:
            order = {'viewed': 0, 'wishlist': 1, 'reading': 2, 'read': 3, 'loved': 4, 'disliked': 5}
            if key not in sig.kind or order.get(kind, -1) > order.get(sig.kind[key], -1):
                sig.kind[key] = kind
        if exclude:
            sig.exclude_keys.add(key)
            sig.exclude_ids.add(book.id)

    # shelves
    for ub in UserBook.objects.filter(user=user).select_related('book'):
        base = {'R': 3.0, 'CR': 1.6, 'TR': 0.9}.get(ub.status, 0.9)
        kind = {'R': 'read', 'CR': 'reading', 'TR': 'wishlist'}.get(ub.status, 'wishlist')
        if ub.is_favorite:
            base += 2.0
            kind = 'loved'
        when = ub.finished_at or ub.updated_at
        add(ub.book, base * (0.55 + 0.45 * _decay(when, HALF_LIFE_SHELF_DAYS)), kind)
        if ub.status == 'R':
            sig.n_read += 1

    # reviews: the rating is the strongest taste signal we have
    for rv in Review.objects.filter(user=user).select_related('book'):
        sig.n_reviewed += 1
        key = book_key(rv.book)
        already = key in sig.strength
        if rv.rating <= 2:
            # Disliked: override whatever the shelf said. 2★ = mild push-away, 1★ = strong.
            add(rv.book, 0.0, None)
            sig.strength[key] = -(3 - rv.rating) * 1.4
            sig.kind[key] = 'disliked'
        else:
            add(rv.book, (rv.rating - 3) * 1.15 + (0.0 if already else 2.0), 'loved' if rv.rating >= 4 else 'read')

    # opened-the-book views (implicit interest, never excluded from recommendations)
    for bv in BookView.objects.filter(user=user).select_related('book').order_by('-last_viewed')[:60]:
        w = min(bv.view_count, 3) * 0.35 * _decay(bv.last_viewed, HALF_LIFE_VIEW_DAYS)
        add(bv.book, w, 'viewed', exclude=False)

    # "Not interested"
    for hr in HiddenRecommendation.objects.filter(user=user).select_related('book'):
        key = book_key(hr.book)
        sig.hidden_keys.add(key)
        sig.n_hidden += 1
        add(hr.book, -2.2, None)

    # searches
    seen_q = set()
    for log in SearchLog.objects.filter(user=user).order_by('-searched_at')[:25]:
        q = (log.query or '').strip()
        if not q or q.lower() in seen_q or q.isdigit():
            continue
        seen_q.add(q.lower())
        sig.searches.append((q, 1.3 * _decay(log.searched_at, HALF_LIFE_SEARCH_DAYS)))
    sig.n_searches = len(sig.searches)

    for k in list(sig.strength):
        sig.strength[k] = max(-4.0, min(8.0, sig.strength[k]))

    sig.count = (len([k for k, v in sig.strength.items() if v > 0.5 and sig.kind.get(k) in ('read', 'loved', 'reading', 'wishlist')])
                 + sig.n_reviewed + min(sig.n_searches, 5))
    return sig


# ---------------------------------------------------------------- candidate pool
def expand_pool(user, sig=None):
    """Pull a few fresh books from Google Books that match the reader's taste into the local catalogue.
    Cheap (<=5 API calls) and rate-limited per user. Returns how many new books were cached."""
    from .services import search_and_cache_books    # local import: avoids a circular import

    if not cache.add(f'rw_expand:{user.id}', 1, EXPAND_LOCK_SECONDS):
        return 0
    sig = sig or collect_signals(user)
    before = Book.objects.count()

    queries = []
    top = sorted((k for k, v in sig.strength.items() if v > 1.0), key=lambda k: -sig.strength[k])
    authors, cats = Counter(), Counter()
    for k in top[:12]:
        b = sig.book_for_key[k]
        a = (b.authors or '').split(',')[0].strip()
        if a and a.lower() != 'unknown author':
            authors[a] += sig.strength[k]
        for c in _categories(b):
            cats[c] += sig.strength[k]
    for a, _ in authors.most_common(2):
        queries.append(f'inauthor:"{a}"')
    for c, _ in cats.most_common(2):
        queries.append(f'subject:{c}')
    for q, _w in sig.searches[:2]:
        queries.append(q)

    for q in queries[:5]:
        try:
            search_and_cache_books(q, max_results=15)
        except Exception as exc:                      # network hiccups must never break the home page
            print(f'[Recommender expand] {q!r}: {exc}')
    added = Book.objects.count() - before
    if added:
        invalidate(user.id)
    return added


# ---------------------------------------------------------------- collaborative filtering
def _crowd_scores(user, my_strength):
    """User-user collaborative filtering on *works*. Returns (scores_by_key, supporters_by_key)."""
    my_pos = {k: v for k, v in my_strength.items() if v > 0}
    if not my_pos:
        return {}, {}

    shelf_rows = (UserBook.objects.exclude(user=user)
                  .values('user_id', 'book_id', 'status', 'is_favorite')[:40000])
    review_rows = (Review.objects.exclude(user=user).filter(is_hidden=False)
                   .values('user_id', 'book_id', 'rating')[:20000])

    book_ids = {r['book_id'] for r in shelf_rows} | {r['book_id'] for r in review_rows}
    if not book_ids:
        return {}, {}
    key_of = {b['id']: f"{_norm(b['title'])}|{_norm((b['authors'] or '').split(',')[0])}"
              for b in Book.objects.filter(id__in=book_ids).values('id', 'title', 'authors')}

    others = defaultdict(lambda: defaultdict(float))
    for r in shelf_rows:
        k = key_of.get(r['book_id'])
        if not k:
            continue
        v = {'R': 1.0, 'CR': 0.6, 'TR': 0.3}.get(r['status'], 0.3) + (1.0 if r['is_favorite'] else 0.0)
        others[r['user_id']][k] += v
    for r in review_rows:
        k = key_of.get(r['book_id'])
        if k:
            others[r['user_id']][k] += (r['rating'] - 3) * 0.6

    my_norm = math.sqrt(sum(v * v for v in my_pos.values())) or 1.0
    neighbours = []
    for uid, items in others.items():
        shared = [k for k in my_pos if items.get(k, 0) > 0]
        if not shared:
            continue
        dot = sum(my_pos[k] * items[k] for k in shared)
        their_norm = math.sqrt(sum(v * v for v in items.values() if v > 0)) or 1.0
        sim = dot / (my_norm * their_norm)
        if sim > 0:
            neighbours.append((sim, items))
    neighbours.sort(key=lambda x: -x[0])

    scores, supporters = defaultdict(float), defaultdict(int)
    for sim, items in neighbours[:40]:
        for k, v in items.items():
            if v > 0.5 and k not in my_strength:
                scores[k] += sim * v
                supporters[k] += 1
    return dict(scores), dict(supporters)


# ---------------------------------------------------------------- main scorer
def _community_quality(book_ids):
    agg = {r['book_id']: r for r in
           Review.objects.filter(book_id__in=book_ids, is_hidden=False)
           .values('book_id').annotate(n=Count('id'), avg=Avg('rating'))}
    buzz = {r['book_id']: r['n'] for r in
            UserBook.objects.filter(book_id__in=book_ids).values('book_id').annotate(n=Count('id'))}
    return agg, buzz


def _score_catalogue(user, sig, rng, jitter=0.0):
    """Score every candidate. Returns a dict of arrays + metadata, or None if the catalogue is too small."""
    pool = list(Book.objects.order_by('-cached_at')[:MAX_POOL])
    pool_ids = {b.id for b in pool}
    extra = [b for b in sig.book_for_key.values() if b.id not in pool_ids]
    books = pool + extra
    if len(books) < 3:
        return None

    docs = [_doc(b) for b in books]
    try:
        vec = TfidfVectorizer(stop_words='english', max_features=5000, ngram_range=(1, 2), sublinear_tf=True)
        X = vec.fit_transform(docs)
    except ValueError:
        return None

    idx_of_key = defaultdict(list)
    for i, b in enumerate(books):
        idx_of_key[book_key(b)].append(i)

    # --- taste vector (positive anchors pull, negative anchors push away, searches add intent)
    pos_keys = sorted((k for k, v in sig.strength.items() if v > 0.5), key=lambda k: -sig.strength[k])[:30]
    neg_keys = [k for k, v in sig.strength.items() if v < -0.5]
    taste = np.zeros(X.shape[1])
    for k in pos_keys:
        for i in idx_of_key.get(k, [])[:1]:
            taste += sig.strength[k] * X[i].toarray().ravel()
    search_vecs = []
    for q, w in sig.searches[:10]:
        qv = vec.transform([q]).toarray().ravel()
        search_vecs.append((q, qv, w))
        taste += w * qv
    norm = np.linalg.norm(taste)
    content = (X @ (taste / norm)) if norm > 0 else np.zeros(len(books))
    content = np.asarray(content).ravel()

    # push away from disliked / hidden works
    for k in neg_keys:
        for i in idx_of_key.get(k, [])[:1]:
            sim = np.asarray(X @ X[i].toarray().ravel()).ravel()
            content = content - 0.5 * np.clip(sim, 0, None) * min(1.0, abs(sig.strength[k]) / 2.5)

    # --- best "because you read ..." anchor for every candidate
    anchor_rows, anchor_keys = [], []
    for k in pos_keys[:20]:
        ids = idx_of_key.get(k)
        if ids and sig.kind.get(k) in ('read', 'loved', 'reading'):
            anchor_rows.append(ids[0])
            anchor_keys.append(k)
    best_anchor = [None] * len(books)
    best_anchor_sim = np.zeros(len(books))
    if anchor_rows:
        A = X[anchor_rows]
        S = (X @ A.T).toarray()
        maxs = max(sig.strength[k] for k in anchor_keys) or 1.0
        boost = np.array([0.7 + 0.3 * (sig.strength[k] / maxs) for k in anchor_keys])
        arg = (S * boost).argmax(axis=1)
        for i in range(len(books)):
            best_anchor[i] = anchor_keys[arg[i]]
            best_anchor_sim[i] = S[i, arg[i]]

    # --- collaborative filtering
    crowd_by_key, supporters_by_key = _crowd_scores(user, sig.strength)

    # --- author + genre affinity
    author_aff, genre_aff = Counter(), Counter()
    for k in pos_keys:
        b = sig.book_for_key[k]
        w = sig.strength[k]
        a = _primary_author(b)
        if a and a != 'unknown author':
            author_aff[a] += w
        for c in _categories(b):
            genre_aff[c.lower()] += w
    a_max = max(author_aff.values(), default=1.0)
    g_total = sum(genre_aff.values()) or 1.0

    # --- quality prior
    agg, buzz = _community_quality([b.id for b in books])
    b_max = max(buzz.values(), default=1)

    # language the reader mostly reads
    langs = Counter(sig.book_for_key[k].language for k in pos_keys if sig.book_for_key[k].language)
    main_lang = langs.most_common(1)[0][0] if langs else None

    n = len(books)
    crowd = np.zeros(n); author = np.zeros(n); genre = np.zeros(n); quality = np.zeros(n)
    lang_mult = np.ones(n)
    for i, b in enumerate(books):
        k = book_key(b)
        crowd[i] = crowd_by_key.get(k, 0.0)
        a = _primary_author(b)
        author[i] = min(1.0, author_aff.get(a, 0.0) / a_max) if a_max else 0.0
        genre[i] = min(1.0, sum(genre_aff.get(c.lower(), 0.0) for c in _categories(b)) / g_total * 1.6)
        g_avg = b.average_rating or 0.0
        a_row = agg.get(b.id)
        total = (g_avg * 3 if g_avg else 3.5 * 3) + (a_row['avg'] * a_row['n'] if a_row else 0)
        cnt = 3 + (a_row['n'] if a_row else 0)
        rating_part = (total / cnt) / 5.0
        buzz_part = math.log1p(buzz.get(b.id, 0)) / math.log1p(b_max) if b_max else 0.0
        quality[i] = 0.82 * rating_part + 0.18 * buzz_part
        if main_lang and b.language and b.language != main_lang:
            lang_mult[i] = 0.6

    have_crowd = crowd.max() > 0
    w = dict(WEIGHTS)
    if not have_crowd:                       # no neighbours yet: hand the crowd's share to content + quality
        w['content'] += 0.15
        w['quality'] += 0.07
        w['crowd'] = 0.0
    parts = {
        'content': _minmax(np.clip(content, 0, None)) if content.max() > 0 else np.zeros(n),
        'crowd': _minmax(crowd), 'author': author, 'genre': genre, 'quality': _minmax(quality),
    }
    final = sum(w[name] * parts[name] for name in w) * lang_mult
    if jitter:
        final = final + np.array([rng.uniform(-jitter, jitter) for _ in range(n)])

    return {
        'books': books, 'X': X, 'final': final, 'parts': parts, 'content_raw': content,
        'best_anchor': best_anchor, 'best_anchor_sim': best_anchor_sim,
        'supporters': supporters_by_key, 'search_vecs': search_vecs, 'vec': vec,
        'author_aff': author_aff, 'genre_aff': genre_aff, 'idx_of_key': idx_of_key,
        'agg': agg, 'quality_raw': quality,
    }


# ---------------------------------------------------------------- explanations
def _reasons(i, S, sig):
    books = S['books']
    b = books[i]
    key = book_key(b)
    reasons = []

    ak = S['best_anchor'][i]
    if ak and S['best_anchor_sim'][i] >= 0.10:
        anchor = sig.book_for_key[ak]
        verb = 'loved' if sig.kind.get(ak) == 'loved' else ('are reading' if sig.kind.get(ak) == 'reading' else 'read')
        reasons.append(('book', f"Because you {verb} {anchor.title}"))

    n_sup = S['supporters'].get(key, 0)
    if n_sup >= 1:
        reasons.append(('crowd', f"{n_sup} reader{'s' if n_sup != 1 else ''} with similar taste enjoyed this"))


    # strongest search match
    best_q, best_s = None, 0.0
    row = S['X'][i].toarray().ravel()
    for q, qv, _w in S['search_vecs']:
        nq = np.linalg.norm(qv)
        if nq:
            s = float(row @ qv / nq)
            if s > best_s:
                best_q, best_s = q, s
    if best_q and best_s >= 0.18:
        reasons.append(('search', f"Matches your search “{best_q[:28]}”"))

    pa = _primary_author(b)
    if pa and S['author_aff'].get(pa, 0) > 1.0:
        reasons.append(('author', f"More from {b.authors.split(',')[0].strip()}"))

    cats = _categories(b)
    top_cat = next((c for c in cats if S['genre_aff'].get(c.lower(), 0) > 0), None)
    if top_cat and len(reasons) < 2:
        reasons.append(('genre', f"You enjoy {top_cat}"))

    if len(reasons) < 2 and (b.average_rating or 0) >= 4.2:
        reasons.append(('quality', f"Highly rated ({b.average_rating:.1f}★)"))
    return reasons[:2]


def _pack(i, S, sig, score=None):
    b = S['books'][i]
    s = float(S['final'][i] if score is None else score)
    return {
        'book': b,
        'match': int(max(38, min(99, round(40 + 62 * s)))),
        'reasons': _reasons(i, S, sig),
    }


# ---------------------------------------------------------------- re-ranking & sections
def _mmr(S, candidates, k, lam=0.74, per_author=2):
    """Maximal Marginal Relevance: keep relevance high but avoid near-duplicates and author pile-ups."""
    X, final, books = S['X'], S['final'], S['books']
    chosen, authors = [], Counter()
    pool = list(candidates)
    while pool and len(chosen) < k:
        best, best_val = None, -1e9
        for i in pool:
            if authors[_primary_author(books[i])] >= per_author:
                continue
            div = 0.0
            if chosen:
                v = X[i]
                div = max(float(v.multiply(X[j]).sum()) for j in chosen)
            val = lam * final[i] - (1 - lam) * div
            if val > best_val:
                best, best_val = i, val
        if best is None:
            break
        chosen.append(best)
        authors[_primary_author(books[best])] += 1
        pool.remove(best)
    return chosen


def _taste_summary(sig):
    genres = Counter()
    for k, v in sig.strength.items():
        if v > 0.5:
            for c in _categories(sig.book_for_key[k]):
                genres[c] += v
    total = sum(genres.values()) or 1.0
    top = [(g, int(round(100 * v / total))) for g, v in genres.most_common(5)]
    authors = Counter()
    for k, v in sig.strength.items():
        if v > 1.5:
            a = (sig.book_for_key[k].authors or '').split(',')[0].strip()
            if a and a.lower() != 'unknown author':
                authors[a] += v
    persona = 'New reader'
    if top:
        persona = f"{top[0][0]} devotee" if top[0][1] >= 50 else ('Genre explorer' if len(top) >= 4 else f"{top[0][0]} fan")
    return {
        'genres': top,
        'authors': [a for a, _ in authors.most_common(4)],
        'persona': persona,
        'n_read': sig.n_read, 'n_reviewed': sig.n_reviewed, 'n_searches': sig.n_searches, 'n_hidden': sig.n_hidden,
    }


def _popular(sig, limit=12):
    """Cold start: well-rated, well-loved books across genres."""
    books = list(Book.objects.exclude(id__in=sig.exclude_ids).order_by('-average_rating', '-cached_at')[:300])
    agg, buzz = _community_quality([b.id for b in books])
    scored = []
    for b in books:
        a = agg.get(b.id)
        rating = ((b.average_rating or 3.5) * 3 + (a['avg'] * a['n'] if a else 0)) / (3 + (a['n'] if a else 0))
        scored.append((rating + 0.3 * math.log1p(buzz.get(b.id, 0)), b))
    scored.sort(key=lambda x: -x[0])
    seen, out = set(), []
    for _, b in scored:
        key = book_key(b)
        if key in seen or key in sig.exclude_keys:
            continue
        seen.add(key)
        out.append({'book': b, 'match': None, 'reasons': [('quality', 'Popular with ReadWell readers')]})
        if len(out) >= limit:
            break
    return out


def _build_home_recommendations_core(user, refresh=False, use_cache=True):
    """Everything the home page needs, in one dict. Cached for a few minutes; invalidated by signals."""
    key = cache_key(user.id)
    if use_cache and not refresh:
        hit = cache.get(key)
        if hit is not None:
            return hit

    sig = collect_signals(user)
    today_seed = f"{user.id}-{date.today().isoformat()}"
    rng = random.Random(random.random() if refresh else today_seed)

    result = {
        'personal': False, 'top_picks': [], 'because': [], 'from_searches': [], 'crowd': [],
        'authors': [], 'surprise': [], 'popular': [], 'taste': _taste_summary(sig),
        'signal_count': sig.count, 'unlock_target': 5, 'needs_expand': False,
    }

    S = None
    if sig.count >= MIN_SIGNALS_FOR_PERSONAL:
        try:
            S = _score_catalogue(user, sig, rng, jitter=0.035 if refresh else 0.0)
        except Exception as exc:
            print(f'[Recommender] scoring failed: {exc}')
            S = None

    if S is None:
        result['popular'] = _popular(sig)
        cache.set(key, result, CACHE_SECONDS)
        return result

    result['personal'] = True
    books = S['books']
    seen_keys = set(sig.exclude_keys)

    # eligible candidates: not owned/seen/hidden, one edition per work
    eligible, taken = [], set()
    for i in np.argsort(-S['final']):
        b = books[int(i)]
        k = book_key(b)
        if k in seen_keys or k in taken or b.id in sig.exclude_ids:
            continue
        taken.add(k)
        eligible.append(int(i))
    if eligible:
        floor = 0.45 * float(S['final'][eligible[0]])
        strong = [i for i in eligible if float(S['final'][i]) >= floor]
        pick_pool = strong if len(strong) >= 3 else eligible[:3]
    else:
        pick_pool = []
    eligible_set = set(eligible)
    shown = set()

    def take(idx_list, limit):
        out = []
        for i in idx_list:
            k = book_key(books[i])
            if k in shown:
                continue
            shown.add(k)
            out.append(i)
            if len(out) >= limit:
                break
        return out

    # 1) Top picks — relevance + diversity
    picks = _mmr(S, pick_pool[:80], 12)
    for i in take(picks, 12):
        result['top_picks'].append(_pack(i, S, sig))

    # 2) "Because you read X" rows for the two strongest anchors
    anchors = sorted((k for k in S['idx_of_key'] if sig.kind.get(k) in ('loved', 'read') and sig.strength.get(k, 0) > 1.5),
                     key=lambda k: -sig.strength[k])[:6]
    for ak in anchors[:2]:
        row = S['X'][S['idx_of_key'][ak][0]]
        sims = np.asarray((S['X'] @ row.T).todense()).ravel()
        order = [i for i in np.argsort(-sims) if int(i) in eligible_set]
        items = take([int(i) for i in order[:30]], 6)
        if len(items) >= 3:
            a = sig.book_for_key[ak]
            result['because'].append({
                'anchor_title': a.title,
                'loved': sig.kind.get(ak) == 'loved',
                'items': [{'book': books[i], 'match': int(max(38, min(99, round(45 + 60 * float(sims[i]))))),
                           'reasons': [('book', f"Similar to {a.title[:34]}")]} for i in items],
            })

    # 3) "Since you searched ..." rows
    for q, qv, _w in S['search_vecs'][:3]:
        if not np.linalg.norm(qv):
            continue
        sims = np.asarray(S['X'] @ (qv / np.linalg.norm(qv))).ravel()
        order = [int(i) for i in np.argsort(-sims) if int(i) in eligible_set and sims[i] > 0.05]
        items = take(order[:24], 6)
        if len(items) >= 3:
            result['from_searches'].append({
                'query': q,
                'items': [{'book': books[i], 'match': int(max(38, min(99, round(45 + 60 * float(sims[i]))))),
                           'reasons': [('search', f"Matches “{q[:28]}”")]} for i in items],
            })
        if len(result['from_searches']) >= 2:
            break

    # 4) Readers like you
    crowd_order = sorted(eligible, key=lambda i: -S['parts']['crowd'][i])
    crowd_order = [i for i in crowd_order if S['parts']['crowd'][i] > 0]
    for i in take(crowd_order, 6):
        result['crowd'].append(_pack(i, S, sig))

    # 5) More from authors you love
    author_order = [i for i in eligible if S['parts']['author'][i] > 0.4]
    author_order.sort(key=lambda i: -(S['parts']['author'][i] + 0.4 * S['final'][i]))
    for i in take(author_order, 6):
        result['authors'].append(_pack(i, S, sig))

    # 6) Daily surprise — well-rated books outside the reader's usual genres
    top_genres = {g.lower() for g, _ in result['taste']['genres'][:3]}
    wild = []
    for i in eligible:
        cats = {c.lower() for c in _categories(books[i])}
        if cats and not (cats & top_genres) and S['parts']['quality'][i] > 0.55:
            wild.append(i)
    rng.shuffle(wild)
    for i in take(wild, 6):
        item = _pack(i, S, sig)
        cat = (_categories(books[i]) or ['something new'])[0]
        item['reasons'] = [('surprise', f"Try something different: {cat}")]
        item['match'] = None
        result['surprise'].append(item)

    result['needs_expand'] = len(eligible) < 60 or len(result['top_picks']) < 8
    cache.set(key, result, CACHE_SECONDS)
    return result


# ---------------------------------------------------------------- reader compatibility (public profiles)
def reader_compatibility(viewer, other):
    """How alike two readers are, from the books they've *both* made visible to us. Returns None if no data."""
    mine = {book_key(ub.book): ub for ub in UserBook.objects.filter(user=viewer, status='R').select_related('book')}
    theirs = {book_key(ub.book): ub for ub in UserBook.objects.filter(user=other, status='R').select_related('book')}
    if not mine or not theirs:
        return None
    shared_keys = set(mine) & set(theirs)
    jaccard = len(shared_keys) / len(set(mine) | set(theirs))

    def genre_vec(entries):
        c = Counter()
        for ub in entries.values():
            for g in _categories(ub.book):
                c[g.lower()] += 1
        return c
    gm, gt = genre_vec(mine), genre_vec(theirs)
    keys = set(gm) | set(gt)
    dot = sum(gm[k] * gt[k] for k in keys)
    denom = math.sqrt(sum(v * v for v in gm.values())) * math.sqrt(sum(v * v for v in gt.values()))
    genre_cos = dot / denom if denom else 0.0

    score = int(round(100 * min(1.0, 0.45 * min(1.0, jaccard * 4) + 0.55 * genre_cos)))
    shared_genres = [g.title() for g, _ in sorted(((k, min(gm[k], gt[k])) for k in keys if k in gm and k in gt),
                                                  key=lambda x: -x[1])[:3]]
    return {'score': score, 'shared_books': [mine[k].book for k in list(shared_keys)[:6]],
            'shared_count': len(shared_keys), 'shared_genres': shared_genres}


def picks_from_reader_shelf(viewer, other, limit=6):
    """Books on `other`'s (public) read shelf that `viewer` hasn't touched, ranked by the viewer's taste."""
    sig = collect_signals(viewer)
    theirs = (UserBook.objects.filter(user=other, status='R').select_related('book')
              .order_by('-is_favorite', '-finished_at'))
    cands = [ub.book for ub in theirs if book_key(ub.book) not in sig.exclude_keys]
    if not cands:
        return []
    try:
        S = _score_catalogue(viewer, sig, random.Random(1))
    except Exception:
        S = None
    if S is None:
        return cands[:limit]
    score_of = {book_key(b): float(S['final'][i]) for i, b in enumerate(S['books'])}
    cands.sort(key=lambda b: -score_of.get(book_key(b), 0.0))
    return cands[:limit]


# ===================== Readers you follow (added) =====================
def followed_picks(user, limit=8):
    """Books that readers you follow rated 4+ stars and that aren't on your shelves yet."""
    from .models import Follow
    ids = list(Follow.objects.filter(follower=user).values_list('following_id', flat=True))
    if not ids:
        return []
    sig = collect_signals(user)
    reviews = (Review.objects.filter(user_id__in=ids, is_hidden=False, rating__gte=4, user__is_blocked=False)
               .select_related('book', 'user').order_by('-rating', '-created_at')[:80])
    seen, out = set(), []
    for rv in reviews:
        k = book_key(rv.book)
        if k in sig.exclude_keys or k in seen:
            continue
        seen.add(k)
        who = (rv.user.full_name or rv.user.username).split()[0]
        out.append({'book': rv.book, 'match': None, 'reviewer': rv.user,
                    'reasons': [('follow', f"{who} rated it {rv.rating}\u2605")]})
        if len(out) >= limit:
            break
    return out


def build_home_recommendations(user, refresh=False, use_cache=True):
    result = _build_home_recommendations_core(user, refresh=refresh, use_cache=use_cache)
    result = dict(result)
    try:
        result['following'] = followed_picks(user)
    except Exception as exc:
        print(f'[Recommender] followed_picks failed: {exc}')
        result['following'] = []
    return result
