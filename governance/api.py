import re
from typing import Literal

from django.conf import settings
from django.contrib.auth.decorators import login_required
from ninja import NinjaAPI, Schema
from ninja.parser import Parser

from governance.accounts.api import router as accounts_router
from governance.accounts.api_auth import user_auth
from governance.help import PAGES
from governance.meetings.api import router as meetings_router
from governance.proposals.api import router as proposals_router
from governance.roles.api import router as roles_router


class NoNULParser(Parser):
    """Refuses NUL characters, which PostgreSQL's texts can't have (the
    forms refuse them too)"""

    def parse_body(self, request):
        # Escaped in JSON, but not the text "\\u0000" (a backslash escaped)
        if re.search(rb"(?<!\\)(?:\\\\)*\\u0000", request.body):
            raise ValueError("NUL characters aren't allowed")
        return super().parse_body(request)


api = NinjaAPI(
    title="Governance",
    parser=NoNULParser(),
    auth=user_auth(),
    docs_decorator=login_required,
    urls_namespace="api",
)
api.add_router("/", accounts_router)
api.add_router("/", roles_router)
api.add_router("/", proposals_router)
api.add_router("/", meetings_router)


class ConstitutionOut(Schema):
    language: str
    markdown: str


@api.get("constitution/", response=ConstitutionOut)
def constitution(request, *, language: Literal["en", "de"] = "en"):
    """The Holacracy Constitution 5.0 the app follows, as Markdown, like
    /help/constitution/"""
    path = settings.BASE_DIR / "docs" / PAGES[language]["constitution"]
    return {"language": language, "markdown": path.read_text()}
