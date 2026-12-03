"""Send a diagnostics report to the developer (only when the user presses the button).

The report goes to the Yaytsa Cloud database (Firestore, collection yaytsegateReports): anyone may add
one report, only the site's administrators can read them. The text is the same one the user sees in
the window, with names, addresses, e-mail and server keys already hidden by diagnostics.report().
"""
import json
import urllib.request
from uuid import uuid4

import product

PROJECT = "yaytsa-cloud"
API_KEY = "AIzaSyB5N_ynBpx9cD8cyy4da_HFMHVc-qZ_YyU"   # the site's public web key, not a secret
COLLECTION = "yaytsegateReports"
LIMIT = 300_000


def send(text, timeout=20):
    """Returns a short report number the user can mention when writing to the developer."""
    text = text[-LIMIT:]
    number = uuid4().hex[:12]
    base = f"projects/{PROJECT}/databases/(default)/documents"
    body = {"writes": [{
        "update": {"name": f"{base}/{COLLECTION}/{number}",
                   "fields": {"text": {"stringValue": text}, "version": {"stringValue": product.VERSION}}},
        "updateTransforms": [{"fieldPath": "sent", "setToServerValue": "REQUEST_TIME"}],
        "currentDocument": {"exists": False},
    }]}
    request = urllib.request.Request(
        f"https://firestore.googleapis.com/v1/{base}:commit?key={API_KEY}",
        data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        answer.read()
    return number
