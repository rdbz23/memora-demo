"""Lambda handler for GET /upload-url (regional SigV4 S3 presigned URL)."""

from services import s3_service
from shared.responses import build_response, get_logger

logger = get_logger(__name__)


def handler(event, context):
    method = (event.get("httpMethod") or "").upper()
    if method == "OPTIONS":
        return build_response(200)

    if method != "GET":
        return build_response(405, {"error": f"Méthode HTTP non supportée : {method}"})

    try:
        query_params = event.get("queryStringParameters") or {}
        result = s3_service.create_presigned_upload(query_params.get("mimetype"))
        return build_response(200, result)
    except ValueError as exc:
        return build_response(400, {"error": str(exc)})
    except RuntimeError as exc:
        logger.error("Configuration error in presign handler: %s", exc)
        return build_response(500, {"error": "Service d'upload S3 non configuré côté serveur."})
    except Exception as exc:
        logger.exception("Unhandled error in presign handler: %s", exc)
        return build_response(500, {"error": "Impossible de générer l'URL d'upload S3."})
