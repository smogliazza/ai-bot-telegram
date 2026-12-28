import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
threads = 4
timeout = 60
max_requests = 1000
max_requests_jitter = 100
# The proxy writes the access log. Application logs go out as JSON through Django's LOGGING.
errorlog = "-"
