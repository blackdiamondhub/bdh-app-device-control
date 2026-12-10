from django.apps import AppConfig


class DeviceControlConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'device_control'

    def ready(self):
        import sys

        from . import worker

        if sys.argv and worker._is_runtime(sys.argv[0]):
            # Only in the app's own container, never inside the hub.
            from .plan import imaging

            imaging.tune_malloc()
        if worker.should_start():
            worker.start()
