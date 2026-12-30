from django.contrib.auth.views import LoginView

from .forms import SignInForm


class SignInView(LoginView):
    authentication_form = SignInForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True
