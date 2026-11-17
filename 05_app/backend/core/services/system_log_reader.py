"""Read-only access and safe error-detail presentation for No.30 system logs."""

from core.models import SystemLog


SAFE_ERROR_INFO_FORMAT = "project-a.error-info.v1"
SAFE_ERROR_CODES = {
    "VISIT_SCHEDULE_ERROR": "来所予定処理のエラー",
    "HOLIDAY_IMPORT_ERROR": "祝日CSV処理のエラー",
    "FACILITY_OPERATION_ERROR": "施設運営設定処理のエラー",
}


def make_safe_error_info(code):
    """Build the only error-info structure whose contents are approved for display."""
    if code not in SAFE_ERROR_CODES:
        raise ValueError("Unknown No.30 safe error code")
    return {"format": SAFE_ERROR_INFO_FORMAT, "code": code}


def safe_error_info_label(value):
    """Return a fixed label only for an exact, recognized safe structure."""
    if type(value) is not dict or set(value) != {"format", "code"}:
        return None
    if value.get("format") != SAFE_ERROR_INFO_FORMAT:
        return None
    code = value.get("code")
    if type(code) is not str or code not in SAFE_ERROR_CODES:
        return None
    return f"{SAFE_ERROR_CODES[code]}（{code}）"


def system_logs_for_search(*, start_date=None, end_date=None, log_levels=(), source="", system_log_id=None):
    """Return a lazy, filtered queryset; pagination remains server-side."""
    queryset = SystemLog.objects.all()
    if start_date:
        queryset = queryset.filter(occurred_at__date__gte=start_date)
    if end_date:
        queryset = queryset.filter(occurred_at__date__lte=end_date)
    if log_levels:
        queryset = queryset.filter(log_level__in=log_levels)
    if source:
        queryset = queryset.filter(source__icontains=source)
    if system_log_id is not None:
        queryset = queryset.filter(pk=system_log_id)
    return queryset.order_by("-occurred_at", "pk")
