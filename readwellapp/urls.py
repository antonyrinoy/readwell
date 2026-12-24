from django.urls import path
from django.contrib.auth.views import LogoutView
from . import views

urlpatterns = [
    path('media/ebooks/<path:filename>', views.protected_ebook, name='protected_ebook'),
    path('premium/order/', views.create_order, name='create_order'),
    # Auth
    path('login/', views.login_view, name='login'),
    path('login/appeal/', views.submit_appeal, name='submit_appeal'),
    path('register/', views.register_request, name='register'),
    path('logout/', LogoutView.as_view(), name='logout'),

    # Discovery & Cached Catalog
    path('', views.home, name='home'),
    path('explore/', views.explore, name='explore'),
    path('recommendations/', views.recommendations_fragment, name='recommendations_fragment'),
    path('recommendations/expand/', views.recommendations_expand, name='recommendations_expand'),
    path('recommendations/hide/', views.recommendations_hide, name='recommendations_hide'),
    path('book-detail/<str:google_books_id>/', views.book_detail_api, name='book_detail_api'),

    # Library, Shelves, Favorites & Goals
    path('library/', views.my_library, name='library'),
    path('library/add/', views.add_to_library, name='add_to_library'),
    path('library/update/<int:entry_id>/', views.update_library_entry, name='update_library_entry'),
    path('library/remove/<int:entry_id>/', views.remove_library_entry, name='remove_library_entry'),

    # Community, Reviews, Comments & Public Profiles
    path('review/add/', views.add_review, name='add_review'),
    path('review/edit/<int:review_id>/', views.edit_review, name='edit_review'),
    path('review/delete/<int:review_id>/', views.delete_review, name='delete_review'),
    path('review/report/<int:review_id>/', views.report_review, name='report_review'),
    path('review/comment/<int:review_id>/', views.add_comment, name='add_comment'),
    path('reader-profile/<str:username>/', views.public_profile, name='public_profile'),
    path('readers/', views.readers, name='readers'),
    path('follow/<str:username>/', views.toggle_follow, name='toggle_follow'),
    path('following/', views.following_feed, name='following_feed'),

    # Personal Profile, Stats & Notifications
    path('profile/', views.user_profile, name='profile'),
    path('profile/delete-account/', views.delete_own_account, name='delete_own_account'),
    path('notifications/read/', views.mark_notifications_read, name='mark_notifications_read'),
    path('theme/', views.set_theme, name='set_theme'),

    # AI Concierge
    path('ai-concierge/', views.ai_concierge, name='ai_concierge'),

    # Subscriptions (Razorpay Test Mode) & In-Browser Ebook Reader
    path('premium/', views.premium_plans, name='premium_plans'),
    path('premium/verify/', views.verify_payment, name='verify_payment'),
    path('read/<int:book_id>/', views.ebook_reader, name='ebook_reader'),
    path('read/<int:book_id>/bookmark/', views.save_bookmark, name='save_bookmark'),
    path('listen/<int:book_id>/', views.ebook_listen, name='ebook_listen'),
    path('focus/tracks/', views.focus_tracks, name='focus_tracks'),
    path('media/focus/<path:filename>', views.protected_focus, name='protected_focus'),
    path('dictionary/', views.dictionary_lookup, name='dictionary_lookup'),

    # Admin Dashboard & Moderation (POST-protected)
    path('admin-panel/', views.admin_panel, name='admin_panel'),
    path('admin-panel/approve/<int:user_id>/', views.approve_user, name='approve_user'),
    path('admin-panel/deny/<int:user_id>/', views.deny_user, name='deny_user'),
    path('admin-panel/block/<int:user_id>/', views.block_user, name='block_user'),
    path('admin-panel/unblock/<int:user_id>/', views.unblock_user, name='unblock_user'),
    path('admin-panel/delete/<int:user_id>/', views.delete_user, name='delete_user'),
    path('admin-panel/appeal/<int:appeal_id>/<str:decision>/', views.resolve_appeal, name='resolve_appeal'),
    path('admin-panel/keep-review/<int:review_id>/', views.keep_review, name='keep_review'),
    path('admin-panel/upload-ebook/', views.upload_ebook, name='upload_ebook'),
    path('admin-panel/focus/add/', views.upload_focus, name='upload_focus'),
    path('admin-panel/focus/delete/<int:track_id>/', views.delete_focus, name='delete_focus'),
    path('chatbot/', views.chatbot, name='chatbot'),
    path('chatbot/history/', views.chatbot_history, name='chatbot_history'),
    path('chatbot/clear/', views.chatbot_clear, name='chatbot_clear'),
]