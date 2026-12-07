"""
api/views.py

Публичное API. Права повторяют веб-интерфейс:

- чтение объявлений и запросов доступно всем, но анонимному и чужому
  пользователю контактные данные не показываются (это делает сериализатор),
  а на модерации, отклонённые и архивные записи наружу не выдаются вовсе;
- создавать, изменять и удалять свои объекты может только владелец —
  участник торговли без блокировки;
- заблокированный администрацией или временно забаненный пользователь не
  имеет доступа к API (те же правила, что и на сайте);
- новое объявление или запрос всегда уходит на модерацию.
"""

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.reverse import reverse
from rest_framework.views import APIView

from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.limits import validate_search
from core.search import product_search
from core.validators import plain_text_error
from notifications.models import NotificationType
from notifications.services import notify_admins

from .permissions import OwnerWriteAccess, PublicReadOnly
from .serializers import (
    AdSerializer,
    AdWriteSerializer,
    BuyRequestSerializer,
    BuyRequestWriteSerializer,
)
from .throttles import AnonRateThrottle, UserRateThrottle, WriteRateThrottle

# throttle_classes задаются явно на каждом представлении: DRF подставляет
# список классов один раз при создании представления, поэтому подменять его
# через settings в тестах бесполезно. Сами лимиты (THROTTLE_RATES) DRF
# читает при создании объекта throttle, то есть на каждый запрос.
READ_THROTTLES = [AnonRateThrottle, UserRateThrottle]
WRITE_THROTTLES = [AnonRateThrottle, UserRateThrottle, WriteRateThrottle]


def _filtered(queryset, request):
    """Фильтр ?search=, одинаковый для объявлений и запросов."""
    search = request.query_params.get("search")
    if search is not None:
        error = plain_text_error(search, "Поиск") or validate_search(search)
        if error:
            raise ValidationError({"search": error})
    return product_search(queryset, search)


READ_PARAMS = [
    OpenApiParameter("search", str, description="Поиск по наименованию товара"),
    OpenApiParameter("page", int, description="Номер страницы"),
    OpenApiParameter("page_size", int, description="Размер страницы: 10, 20 или 50"),
]


class AdListView(generics.ListAPIView):
    """Публичный список объявлений: только прошедшие модерацию."""

    serializer_class = AdSerializer
    permission_classes = [PublicReadOnly]
    throttle_classes = READ_THROTTLES

    def get_queryset(self):
        queryset = Ad.objects.filter(status=AdStatus.PUBLISHED).select_related("seller")
        return _filtered(queryset, self.request).order_by("-created_at")

    @extend_schema(parameters=READ_PARAMS)
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class AdDetailView(generics.RetrieveAPIView):
    """Карточка объявления. Контакт — только владельцу и администратору."""

    serializer_class = AdSerializer
    permission_classes = [PublicReadOnly]
    throttle_classes = READ_THROTTLES

    def get_queryset(self):
        # Чужое объявление на модерации, отклонённое или архивное наружу не
        # выдаём: его не существует для постороннего.
        return Ad.objects.filter(status=AdStatus.PUBLISHED).select_related("seller")


class MyAdListCreateView(generics.ListCreateAPIView):
    """Свои объявления: список всех своих (любого статуса) и создание."""

    permission_classes = [OwnerWriteAccess]
    throttle_classes = WRITE_THROTTLES

    def get_serializer_class(self):
        return AdWriteSerializer if self.request.method == "POST" else AdSerializer

    def get_queryset(self):
        return Ad.objects.filter(seller=self.request.user).select_related("seller")

    @extend_schema(responses={201: AdSerializer})
    def post(self, request, *args, **kwargs):
        serializer = AdWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Статус всегда модерация: мимо неё объявление не публикуется.
        ad = serializer.save(seller=request.user, status=AdStatus.MODERATION)
        notify_admins(
            notif_type=NotificationType.NEW_AD_PENDING,
            text=f"Новое объявление «{ad.product_name}» ожидает модерации.",
            ad=ad,
        )
        return Response(
            AdSerializer(ad, context={"request": request}).data, status=status.HTTP_201_CREATED
        )


class AdOwnerDetailView(APIView):
    """Правка и удаление своего объявления.

    Чужое объявление не находится вовсе: 404 вместо 403 не даёт перебором
    id узнать, какие записи существуют.
    """

    permission_classes = [OwnerWriteAccess]
    throttle_classes = WRITE_THROTTLES
    serializer_class = AdWriteSerializer

    def _get_object(self, request, pk):
        return get_object_or_404(Ad.objects.select_related("seller"), pk=pk, seller=request.user)

    @extend_schema(request=AdWriteSerializer, responses={200: AdSerializer})
    def patch(self, request, pk):
        ad = self._get_object(request, pk)
        serializer = AdWriteSerializer(ad, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        # Правка не возвращает объявление в публикацию: к модерации заново.
        ad = serializer.save(seller=request.user, status=AdStatus.MODERATION)
        notify_admins(
            notif_type=NotificationType.NEW_AD_PENDING,
            text=f"Объявление «{ad.product_name}» изменено и ожидает модерации.",
            ad=ad,
        )
        return Response(AdSerializer(ad, context={"request": request}).data)

    @extend_schema(request=None, responses={204: None})
    def delete(self, request, pk):
        ad = self._get_object(request, pk)
        ad.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def put(self, request, pk):
        # Полная замена — тот же сценарий, что и PATCH.
        return self.patch(request, pk)


class BuyRequestListView(generics.ListAPIView):
    """Публичный список запросов: только прошедшие модерацию."""

    serializer_class = BuyRequestSerializer
    permission_classes = [PublicReadOnly]
    throttle_classes = READ_THROTTLES

    def get_queryset(self):
        queryset = BuyRequest.objects.filter(status=RequestStatus.ACTIVE).select_related("buyer")
        return _filtered(queryset, self.request).order_by("-created_at")

    @extend_schema(parameters=READ_PARAMS)
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class BuyRequestDetailView(generics.RetrieveAPIView):
    """Карточка запроса. Контакт — только владельцу и администратору."""

    serializer_class = BuyRequestSerializer
    permission_classes = [PublicReadOnly]
    throttle_classes = READ_THROTTLES

    def get_queryset(self):
        return BuyRequest.objects.filter(status=RequestStatus.ACTIVE).select_related("buyer")


class MyBuyRequestListCreateView(generics.ListCreateAPIView):
    """Свои запросы: список и создание."""

    permission_classes = [OwnerWriteAccess]
    throttle_classes = WRITE_THROTTLES

    def get_serializer_class(self):
        return BuyRequestWriteSerializer if self.request.method == "POST" else BuyRequestSerializer

    def get_queryset(self):
        return BuyRequest.objects.filter(buyer=self.request.user).select_related("buyer")

    @extend_schema(responses={201: BuyRequestSerializer})
    def post(self, request, *args, **kwargs):
        serializer = BuyRequestWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        buy_request = serializer.save(buyer=request.user, status=RequestStatus.MODERATION)
        notify_admins(
            notif_type=NotificationType.NEW_REQUEST_PENDING,
            text=f"Новый запрос «{buy_request.product_name}» ожидает модерации.",
            buy_request=buy_request,
        )
        return Response(
            BuyRequestSerializer(buy_request, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class BuyRequestOwnerDetailView(APIView):
    """Правка и удаление своего запроса."""

    permission_classes = [OwnerWriteAccess]
    throttle_classes = WRITE_THROTTLES
    serializer_class = BuyRequestWriteSerializer

    def _get_object(self, request, pk):
        return get_object_or_404(
            BuyRequest.objects.select_related("buyer"),
            pk=pk,
            buyer=request.user,
        )

    @extend_schema(request=BuyRequestWriteSerializer, responses={200: BuyRequestSerializer})
    def patch(self, request, pk):
        buy_request = self._get_object(request, pk)
        serializer = BuyRequestWriteSerializer(buy_request, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        buy_request = serializer.save(buyer=request.user, status=RequestStatus.MODERATION)
        notify_admins(
            notif_type=NotificationType.NEW_REQUEST_PENDING,
            text=f"Запрос «{buy_request.product_name}» изменён и ожидает модерации.",
            buy_request=buy_request,
        )
        return Response(BuyRequestSerializer(buy_request, context={"request": request}).data)

    @extend_schema(request=None, responses={204: None})
    def delete(self, request, pk):
        buy_request = self._get_object(request, pk)
        buy_request.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def put(self, request, pk):
        return self.patch(request, pk)


class ApiRootView(APIView):
    """Список разделов API — точка входа для клиента."""

    permission_classes = [PublicReadOnly]
    throttle_classes = READ_THROTTLES

    @extend_schema(exclude=True)
    def get(self, request):
        return Response(
            {
                "ads": reverse("api:ad-list", request=request),
                "requests": reverse("api:request-list", request=request),
                "my_ads": reverse("api:my-ad-list", request=request),
                "my_requests": reverse("api:my-request-list", request=request),
                "schema": reverse("api:schema", request=request),
            }
        )
