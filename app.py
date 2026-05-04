import os
import json
import boto3
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from flask import Flask, jsonify
from aws_xray_sdk.core import xray_recorder
from aws_xray_sdk.ext.flask.middleware import XRayMiddleware
from flask_cors import CORS

app = Flask(__name__)

CORS(app, origins=["http://amruth-s3-frontend.s3-website.ap-south-2.amazonaws.com"])

# X-Ray tracing configuration (optional)
ENABLE_XRAY = os.environ.get("ENABLE_XRAY", "false").lower() == "true"
if ENABLE_XRAY:
    xray_recorder.configure(service="student-service", context_missing="LOG_ERROR")
    XRayMiddleware(app, xray_recorder)

# Configuration from Kubernetes ConfigMap / Environment
REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", "ap-south-2")
COURSE_URL = os.environ.get("COURSE_SERVICE_URL", "http://course-service:3001")

# DynamoDB resource (credentials via IRSA - no hardcoded keys)
dynamodb = boto3.resource("dynamodb", region_name=REGION)
students_table = dynamodb.Table("ammu-student")

# Reusable HTTP session with retry logic
session = requests.Session()
retry_strategy = Retry(
    total=3,
    backoff_factor=0.3,
    status_forcelist=[502, 503, 504],
    allowed_methods=["GET"]
)
session.mount("http://", HTTPAdapter(max_retries=retry_strategy))
session.mount("https://", HTTPAdapter(max_retries=retry_strategy))


@app.route("/health")
def health():
    """Kubernetes liveness/readiness probe endpoint"""
    return jsonify({"status": "ok", "service": "student-service"}), 200


@app.route("/students/<id>", methods=["GET"])
def get_student(id):
    try:
        resp = students_table.get_item(Key={"id": id})
        item = resp.get("Item")
        
        if not item:
            return jsonify({"error": "Student not found"}), 404

        # Enrich with course data (graceful degradation)
        id = item.get("course")
        if id:
            try:
                r = session.get(f"{COURSE_URL}/courses/{id}", timeout=2)
                if r.ok:
                    item["course_details"] = r.json()
                else:
                    item["course_details"] = {"code": id, "title": None, "status": "unavailable"}
            except requests.RequestException as e:
                app.logger.warning(f"Course service unreachable: {e}")
                item["course_details"] = {"code": id, "title": None, "status": "error"}
        
        return jsonify(item), 200
        
    except Exception as e:
        app.logger.error(f"Error fetching student {id}: {e}")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/students", methods=["GET"])
def list_students():
    try:
        resp = students_table.scan(Limit=50)
        return jsonify(resp.get("Items", [])), 200
    except Exception as e:
        app.logger.error(f"Error listing students: {e}")
        return jsonify({"error": "Internal server error"}), 500


if __name__ == "__main__":
    # Local development only - use gunicorn in production
    app.run(host="0.0.0.0", port=3000, debug=False)
