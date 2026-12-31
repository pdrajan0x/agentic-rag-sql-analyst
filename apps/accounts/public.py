from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect

from .models import Membership, User, Workspace
from .permissions import WORKSPACE_SESSION_KEY


class PublicWorkspace:
    """Give each visitor a session-scoped analyst in the published dataset."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if not settings.PUBLIC_WORKSPACE or request.resolver_match.namespace != "workspace":
            return None
        if request.resolver_match.url_name == "workspaces":
            return redirect("workspace:overview")
        workspace = Workspace.objects.filter(
            slug=settings.PUBLIC_WORKSPACE, is_synthetic=True, dataset__isnull=False,
        ).first()
        if workspace is None:
            raise Http404("The published workspace is unavailable.")
        if "visitor_token" not in request.session:
            request.session["visitor_token"] = uuid4().hex
        writing = request.resolver_match.url_name == "ask" and request.method == "POST"
        if writing:
            request.session["has_history"] = True
            if not request.session.session_key:
                request.session.create()

        # Allocate a private owner only when an analysis can create history.
        if request.session.get("has_history"):
            username = "visitor-" + request.session["visitor_token"]
        else:
            username = f"public-reader-{workspace.pk}"
        with transaction.atomic():
            user, created = User.objects.get_or_create(username=username, defaults={"password": "!"})
            if created:
                Membership.objects.create(user=user, workspace=workspace, role=Membership.Role.ANALYST)
            if user.has_usable_password() or not user.is_active or not Membership.objects.filter(
                user=user, workspace=workspace, role=Membership.Role.ANALYST,
            ).exists():
                raise Http404
        request.user = user
        if request.session.get(WORKSPACE_SESSION_KEY) != workspace.pk:
            request.session[WORKSPACE_SESSION_KEY] = workspace.pk
        request.public_workspace = True
        return None
