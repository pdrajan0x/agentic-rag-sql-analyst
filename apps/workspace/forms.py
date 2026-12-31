from django import forms
from django.contrib.auth import get_user_model

from apps.accounts.models import Membership
from apps.assistant.metric_routing import RANKING_CHOICES
from apps.knowledge.rules import MAX_RETURN_DAYS


class AskForm(forms.Form):
    question = forms.CharField(
        label="Question", label_suffix="", max_length=500,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Which cities had the biggest net sales decline last month?"}),
    )
    ranking = forms.ChoiceField(required=False, choices=RANKING_CHOICES)


class ReturnRuleForm(forms.Form):
    category = forms.ChoiceField(label="Checkout category")
    max_days = forms.IntegerField(
        min_value=0, max_value=MAX_RETURN_DAYS, label="Calendar days after delivery",
        help_text="Delivery day is day zero. The last day is included.",
    )
    expected_hash = forms.RegexField(r"\A[0-9a-f]{64}\Z", widget=forms.HiddenInput)
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)

    def __init__(self, *args, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [("", "Choose a category"), *categories]


class MemberForm(forms.Form):
    username = forms.CharField(max_length=150, label="Username")
    role = forms.ChoiceField(choices=[("", "Choose a role"), *Membership.Role.choices], required=False)

    def clean_username(self):
        username = self.cleaned_data["username"]
        try:
            return get_user_model().objects.get(username=username, is_active=True)
        except get_user_model().DoesNotExist:
            raise forms.ValidationError("Enter an active account’s username.") from None

    def clean(self):
        fields = super().clean()
        if self.data.get("action") == "save" and not fields.get("role"):
            self.add_error("role", "Choose a role to save access.")
        return fields
