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
)

urlpatterns = [
    path('token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('books/', BookListAPIView.as_view(), name='api_book_list'),
    path('library/', UserLibraryAPIView.as_view(), name='api_user_library'),
    path('library/update/', UserLibraryUpdateAPIView.as_view(), name='api_user_library_update'),
    path('library/remove/', UserLibraryRemoveAPIView.as_view(), name='api_user_library_remove'),
]