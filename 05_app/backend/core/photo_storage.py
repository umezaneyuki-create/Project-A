"""Private filesystem storage for No.24 photo binaries."""

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.exceptions import SuspiciousOperation
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivatePhotoStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(location=settings.PROJECT_A_PRIVATE_PHOTO_ROOT, base_url=None)

    def url(self, name):
        raise SuspiciousOperation("Private photo files have no public URL.")


private_photo_storage = PrivatePhotoStorage()
