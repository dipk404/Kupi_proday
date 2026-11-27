"""
deals/services.py

Пересчёт рейтинга пользователя по среднему его отзывов. Отзыв может
оставить любой вошедший пользователь другому пользователю (кроме себя
и заблокированных профилей); старые отзывы по сделкам тоже участвуют
в среднем. update_profile_rating пересчитывает seller_profile.rating и
buyer_profile.rating; update_profile_rating_by_pk — удобная обёртка
для вызова по идентификатору (например, после удаления отзыва).
"""

from django.db.models import Avg


def update_profile_rating(user):
    from accounts.models import BuyerProfile, SellerProfile

    from .models import Review

    avg = Review.objects.filter(target=user).aggregate(avg=Avg("rating"))["avg"]
    rating = round(avg, 1) if avg else 0.0

    seller_profile = getattr(user, "seller_profile", None)
    if seller_profile:
        SellerProfile.objects.filter(pk=seller_profile.pk).update(rating=rating)

    buyer_profile = getattr(user, "buyer_profile", None)
    if buyer_profile:
        BuyerProfile.objects.filter(pk=buyer_profile.pk).update(rating=rating)


def update_profile_rating_by_pk(user_pk):
    from accounts.models import User

    try:
        user = User.objects.get(pk=user_pk)
    except User.DoesNotExist:
        return
    update_profile_rating(user)
