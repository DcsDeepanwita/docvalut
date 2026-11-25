from django.shortcuts import render
from rest_framework import status
from rest_framework.response import Response
from django.http import HttpResponse
from repo import models
import os,re,hashlib
from django.db import transaction
from django.conf import settings
from urllib.parse import unquote
from accounts.common import BaseCliView
from asgiref.sync import sync_to_async

class Check_Blob(BaseCliView):
    """
    Check if a blob exists or not
    """
    async def get(self, request):
        repository = request.GET.get("repository")
        digest = request.GET.get("digest")

        blob = await models.Blob.objects.filter(digest=digest).afirst()

        if not blob:
            return Response(status=status.HTTP_404_NOT_FOUND)

        return Response(
            status=status.HTTP_200_OK,
            headers={
                "Docker-Content-Digest": blob.digest,
                "Content-Length": str(blob.size),
                "Docker-Distribution-API-Version": "registry/2.0",
            }
        )


class BlobUploadViewSet(BaseCliView):
    async def post(self, request):
        repository = unquote(request.data.get("repository"))

        repo = await models.Repository.objects.filter(name=repository).afirst()

        if not repo:
            return Response(
                {"error": "Repository not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        session = await models.UploadSession.objects.acreate(
            repo=repo,
            offset=0,
            status="pending"
        )

        return Response(
            status=status.HTTP_202_ACCEPTED,
            headers={
                "Location": f"push/{repository}/blobs/uploads/{session.id}",
                "Docker-Upload-UUID": str(session.id),
                "Range": "0-0",
                "Docker-Distribution-API-Version": "registry/2.0",
            }
        )
        
    async def patch(self, request):
        print("\n========== PATCH UPLOAD ==========")
        repository = request.data.get("repository")
        upload_uuid = request.data.get("upload_uuid")

        session = await models.UploadSession.objects.filter(
            id=upload_uuid,
            repo__name=repository
        ).afirst()

        if not session:
            return Response(
                {"error": "Upload session not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        if session.status != "pending":
            return Response(
                {"error": "Upload session is not pending"},
                status=status.HTTP_400_BAD_REQUEST
            )

        temp_path = session.get_temp_path()
        raw_request = request._request

        def write_chunk():
            os.makedirs(os.path.dirname(temp_path), exist_ok=True)

            received_bytes = 0

            with open(temp_path, "ab") as temp_file:
                while True:
                    chunk = raw_request.read(1024 * 1024)

                    if not chunk:
                        break

                    temp_file.write(chunk)
                    received_bytes += len(chunk)

            return received_bytes, os.path.getsize(temp_path)

        received_bytes, total_size = await sync_to_async(write_chunk)()

        session.offset = total_size
        await session.asave(update_fields=["offset", "updated_at"])

        print("Received bytes:", received_bytes)
        print("Total file size:", session.offset)

        return Response(
            {"message": "Chunk received"},
            status=status.HTTP_202_ACCEPTED,
            headers={
                "Location": f"push/{repository}/blobs/uploads/{upload_uuid}",
                "Docker-Upload-UUID": str(upload_uuid),
                "Range": f"0-{session.offset - 1}" if session.offset else "0-0",
                "Docker-Distribution-API-Version": "registry/2.0",
            }
        )

    async def put(self, request):
        repository = unquote(request.data.get("repository", ""))
        upload_uuid = unquote(request.data.get("upload_uuid", ""))

        print("\n========== FINALIZE BLOB UPLOAD ==========")

        # 1. Find upload session
        session = await models.UploadSession.objects.filter(
            id=upload_uuid,
            repo__name=repository
        ).afirst()

        if not session:
            return Response(
                {"error": "Upload session not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        if session.status != "pending":
            return Response(
                {"error": "Upload session is not pending"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 2. Get expected digest
        expected_digest = unquote(request.query_params.get("digest", ""))

        if not expected_digest or not re.fullmatch(r"sha256:[a-f0-9]{64}", expected_digest):
            return Response(
                {"error": "Invalid SHA-256 digest"},
                status=status.HTTP_400_BAD_REQUEST
            )

        def finalize_upload():
            # 3. Handle temporary file
            temp_path = session.get_temp_path()

            if not os.path.exists(temp_path):
                if session.offset == 0:
                    os.makedirs(os.path.dirname(temp_path), exist_ok=True)
                    open(temp_path, "ab").close()
                else:
                    return {"error": "Temporary upload file not found"}

            # 4. Calculate SHA-256
            sha256 = hashlib.sha256()
            file_size = 0

            with open(temp_path, "rb") as temp_file:
                while chunk := temp_file.read(1024 * 1024):
                    sha256.update(chunk)
                    file_size += len(chunk)

            calculated_digest = f"sha256:{sha256.hexdigest()}"

            print("Expected digest:", expected_digest)
            print("Calculated digest:", calculated_digest)
            print("File size:", file_size)

            # 5. Verify digest
            if calculated_digest != expected_digest:
                return {
                    "digest_mismatch": True,
                    "expected": expected_digest,
                    "calculated": calculated_digest
                }

            # 6. Move to permanent blob storage
            digest_hex = sha256.hexdigest()

            blob_dir = os.path.join(
                settings.MEDIA_ROOT,
                "registry",
                "blobs",
                "sha256",
                digest_hex[:2],
            )

            os.makedirs(blob_dir, exist_ok=True)

            storage_path = os.path.join(blob_dir, digest_hex)

            # 7. Register blob and complete session
            with transaction.atomic():

                existing_blob = models.Blob.objects.filter(
                    digest=expected_digest
                ).first()

                if existing_blob:
                    # Blob already exists: deduplication
                    os.remove(temp_path)
                    storage_path = existing_blob.storage_path

                else:
                    os.replace(temp_path, storage_path)

                    models.Blob.objects.create(
                        digest=expected_digest,
                        size=file_size,
                        storage_path=storage_path,
                    )

                session.status = "completed"
                session.save(update_fields=["status", "updated_at"])

            print("Blob stored:", storage_path)

            return {"success": True}

        result = await sync_to_async(finalize_upload)()

        if "error" in result:
            return Response(
                {"error": result["error"]},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        if result.get("digest_mismatch"):
            return Response(
                {
                    "error": "Digest mismatch",
                    "expected": result["expected"],
                    "calculated": result["calculated"],
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # 8. Return success
        return Response(
            status=status.HTTP_201_CREATED,
            headers={
                "Location": f"push/{repository}/blobs/{expected_digest}",
                "Docker-Content-Digest": expected_digest,
                "Docker-Distribution-API-Version": "registry/2.0",
            }
        )




class ManifestUploadViewSet(BaseCliView):
    async def put(self, request):
        # Get repository and reference from headers
        repository = request.headers.get("X-Repository")
        reference = request.headers.get("X-Reference")

        # Find repository
        print("the repo is ", repository)

        repo = await models.Repository.objects.filter(
            name=repository
        ).afirst()

        if not repo:
            return Response(
                {"error": "Repository not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Read exact manifest bytes
        content = request.body

        if not content:
            return Response(
                {"error": "Empty manifest"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Calculate digest from original bytes
        digest = "sha256:" + hashlib.sha256(content).hexdigest()

        media_type = request.content_type or (
            "application/vnd.oci.image.manifest.v1+json"
        )

        def save_manifest():
            with transaction.atomic():
                manifest, _ = models.Manifest.objects.get_or_create(
                    digest=digest,
                    defaults={
                        "media_type": media_type,
                        "content": content,
                    }
                )

                models.RepositoryManifest.objects.get_or_create(
                    repository=repo,
                    manifest=manifest,
                )

                # Update existing tag or create a new one
                if not reference.startswith("sha256:"):
                    models.Tag.objects.update_or_create(
                        repository=repo,
                        name=reference,
                        defaults={"manifest": manifest},
                    )

        await sync_to_async(save_manifest)()

        return Response(
            status=status.HTTP_201_CREATED,
            headers={
                "Docker-Content-Digest": digest,
                "Location": f"push/{repository}/manifests/{reference}",
            }
        )


    



    