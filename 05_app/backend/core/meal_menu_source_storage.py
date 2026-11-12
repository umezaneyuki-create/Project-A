"""Private filesystem storage for No.7 meal-menu source originals."""

from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivateMealMenuSourceStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(location=settings.PROJECT_A_PRIVATE_MEAL_MENU_SOURCE_ROOT, base_url=None)

    def url(self, name):
        raise SuspiciousOperation("Private meal-menu source files have no public URL.")


private_meal_menu_source_storage = PrivateMealMenuSourceStorage()
