"""No migrations, bootstrap or writes on start."""
import os


def main():
    if os.environ.get("DJANGO_SETTINGS_MODULE") != "core.public_demo.cloud":
        raise RuntimeError("Dedicated settings required")
    import django
    django.setup()
    from django.conf import settings
    from django.db import connections
    from .cloud_gate import guard
    from django.urls import resolve
    if resolve("/").url_name != "demo-entry":
        raise RuntimeError("Missing tour entry")
    guard()
    root = settings.PROJECT_A_PRIVATE_PHOTO_ROOT
    paths = list(root.rglob("*"))
    if (os.access(root.parent, os.W_OK) or len([p for p in paths if p.is_file()]) != 25
            or any(p.is_symlink() or os.access(p, os.W_OK) or not os.access(p, os.R_OK) for p in paths)):
        raise RuntimeError("Expected protected photo edition")
    connections.close_all()
    port = int(os.environ["PORT"])
    args = ["gunicorn","--bind",f"0.0.0.0:{port}","--workers","1","--threads","2",
            "--timeout","45","--worker-tmp-dir","/tmp","--forwarded-allow-ips",""]
    os.execvp("gunicorn",args+["django.core.wsgi:get_wsgi_application()"])


if __name__ == "__main__":
    main()
