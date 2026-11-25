from asgiref.sync import sync_to_async
from rest_framework import status
from rest_framework.response import Response
from django.http import Http404,FileResponse,HttpResponse
from django.shortcuts import get_object_or_404
from repo import models
import os
from accounts.common import BaseCliView


class ManifestDownloadView(BaseCliView):

    async def get(self, request):
        repository = request.GET.get("repository")
        reference = request.GET.get("reference")

        repo = await models.Repository.objects.aget(name=repository)
        if reference.startswith("sha256:"):
            manifest = await models.Manifest.objects.aget(digest=reference)
        else:
            print("the tag is ", reference)
            tag = await models.Tag.objects.select_related("manifest").aget(repository=repo, name=reference)
            manifest = tag.manifest
        print("here is the data")

        response = HttpResponse(
            manifest.content,
            content_type=manifest.media_type,
            status=status.HTTP_200_OK
        )

        response["Docker-Content-Digest"] = manifest.digest

        return response


class BlobDownloadView(BaseCliView):

    async def get_blob(self, repository, digest):
            repo = await models.Repository.objects.filter(name=repository).aexists()
    
            if not repo:
                raise Http404("Repo not found")
    
            print("The digest is ", digest)
    
            blob = await models.Blob.objects.aget(digest=digest)
    
            if not await sync_to_async(os.path.isfile)(blob.storage_path):
                raise Http404("Blob file not found")
    
            return blob


    async def get(self, request):
            repository = request.GET.get("repository")
            digest = request.GET.get("digest")
    
            blob = await self.get_blob(repository, digest)
    
            response = FileResponse(
                open(blob.storage_path, "rb"),
                content_type="application/octet-stream"
            )
    
            response["Content-Length"] = str(blob.size)
            response["Docker-Content-Digest"] = blob.digest
    
            return response

    async def head(self, request):
            repository = request.GET.get("repository")
            digest = request.GET.get("digest")
    
            blob = await self.get_blob(repository, digest)
    
            response = HttpResponse(status=200)
            response["Content-Type"] = "application/octet-stream"
            response["Content-Length"] = str(blob.size)
            response["Docker-Content-Digest"] = blob.digest
    
            return response


class TagListView(BaseCliView):

    async def get(self, request):
        repository = request.GET.get("repository")

        repo = await models.Repository.objects.aget(
            name=repository
        )

        tags = [
            tag async for tag in models.Tag.objects.filter(
                repository=repo
            ).order_by("name").values_list(
                "name",
                flat=True
            )
        ]

        return Response({
            "name": repo.name,
            "tags": tags
        }, status=status.HTTP_200_OK)
