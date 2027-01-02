from django.urls import path

from official_contest import views

app_name = 'official_contest_live'

urlpatterns = [
    path('<str:slug>/', views.PublicLiveRankingView.as_view(), name='live_ranking'),
    path('<str:slug>/data/', views.PublicLiveRankingAjaxView.as_view(), name='live_ranking_data'),
]
