# from rest_framework.viewsets import ViewSet
from rest_framework.authentication import TokenAuthentication,SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from accounts.models import CliToken
from django.utils import timezone
# from rest_framework.views import APIView
from adrf.views import APIView
from adrf.viewsets import ViewSet
from django.core.cache import cache
import hashlib
from asgiref.sync import sync_to_async


class BaseClass(ViewSet):
    authentication_classes = [TokenAuthentication, SessionAuthentication]
    permission_classes = [IsAuthenticated]


class CliTokenAuthentication(BaseAuthentication):

    async def authenticate(self, request):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            raise AuthenticationFailed("CLI token is required.")
        token = auth_header.split(" ", 1)[1].strip()

        # Cache lookup
        cache_key = "cli_token_" + hashlib.sha256(token.encode()).hexdigest()
        cli_token = await sync_to_async(cache.get)(cache_key)

        if cli_token is None:

            cli_token = await CliToken.objects.select_related("user").filter(token=token,is_active=True).afirst()
            if cli_token:
                timeout = 300  # Cache for 5 minutes

                if cli_token.expires_at:
                    remaining_seconds = (cli_token.expires_at - timezone.now()).total_seconds()
                    timeout = max(1, min(timeout, int(remaining_seconds)))
                await sync_to_async(cache.set)( cache_key,cli_token, timeout=timeout)

        if not cli_token:
            raise AuthenticationFailed("Invalid token.")

        if cli_token.expires_at and cli_token.expires_at <= timezone.now():
            await cli_token.adelete()
            await sync_to_async(cache.delete)(cache_key)
            raise AuthenticationFailed("Token has expired.")

        return (cli_token.user, cli_token)

class BaseCliView(APIView):
    authentication_classes = [CliTokenAuthentication]
