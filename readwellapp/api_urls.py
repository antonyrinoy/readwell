from django.urls import path
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)
from .api_views import (
    BookListAPIView,
    UserLibraryAPIView,
    UserLibraryUpdateAPIView,
    UserLibraryRemoveAPIView,
    PremiumStatusAPIView,
    PremiumCreateOrderAPIView,
    PremiumVerifyPaymentAPIView,
    DiscoverAPIView,
    ProfileAPIView,
    NotificationsAPIView,
    NotificationsMarkReadAPIView,
)


urlpatterns = [
    path('token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('books/', BookListAPIView.as_view(), name='api_book_list'),
    path('library/', UserLibraryAPIView.as_view(), name='api_user_library'),
    path('library/update/', UserLibraryUpdateAPIView.as_view(), name='api_user_library_update'),
    path('library/remove/', UserLibraryRemoveAPIView.as_view(), name='api_user_library_remove'),
    path('premium/status/', PremiumStatusAPIView.as_view(), name='api_premium_status'),
    path('premium/order/', PremiumCreateOrderAPIView.as_view(), name='api_premium_order'),
    path('premium/verify/', PremiumVerifyPaymentAPIView.as_view(), name='api_premium_verify'),
    path('discover/', DiscoverAPIView.as_view(), name='api_discover'),
    path('profile/', ProfileAPIView.as_view(), name='api_profile'),
    path('notifications/', NotificationsAPIView.as_view(), name='api_notifications'),
    path('notifications/read/', NotificationsMarkReadAPIView.as_view(), name='api_notifications_read'),
]