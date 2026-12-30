from django import forms
from django.contrib.auth import get_user_model

from apps.accounts.models import Membership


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
