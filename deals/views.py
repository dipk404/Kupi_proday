from django import forms
from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from accounts.permissions import NotBannedMixin
from .models import Deal, Review

User = get_user_model()


class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ["rating", "comment"]
        widgets = {
            "rating": forms.Select(attrs={"class": "form-select"}),
            "comment": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }


@login_required
def deal_reviews_view(request, deal_pk):
    deal = get_object_or_404(Deal, pk=deal_pk)
    reviews = deal.reviews.select_related("author", "target")
    existing_author_ids = reviews.values_list("author_id", flat=True)

    if request.method == "POST" and request.user.pk not in existing_author_ids:
        form = ReviewForm(request.POST)
        if form.is_valid():
            other_user = _get_other_participant(deal, request.user)
            if other_user is None:
                messages.error(request, "Невозможно определить второго участника сделки.")
                return redirect("core:archive")
            review = form.save(commit=False)
            review.deal = deal
            review.author = request.user
            review.target = other_user
            review.save()
            messages.success(request, "Отзыв оставлен.")
            return redirect("deals:deal_reviews", deal_pk=deal.pk)
    else:
        form = ReviewForm()

    return render(request, "deals/deal_reviews.html", {
        "deal": deal,
        "reviews": reviews,
        "form": form,
        "author_ids": list(existing_author_ids),
    })


def _get_other_participant(deal, user):
    ad_seller = deal.match.ad.seller
    req_buyer = deal.match.request.buyer
    if user == ad_seller:
        return req_buyer
    if user == req_buyer:
        return ad_seller
    return None
