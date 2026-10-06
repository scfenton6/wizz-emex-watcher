import functions_framework

import gh_check


@functions_framework.http
def check(request):
    try:
        gh_check.main()
    except Exception as exc:
        gh_check.log(f"ERROR: {exc}")
        # Non-2xx so Cloud Scheduler records the run as failed.
        return f"error: {exc}", 500
    return "ok", 200
