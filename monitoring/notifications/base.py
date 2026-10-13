from abc import ABC, abstractmethod


class NotificationProvider(ABC):
    @abstractmethod
    def send_down_alert(self, incident):
        raise NotImplementedError

    @abstractmethod
    def send_recovery_alert(self, incident):
        raise NotImplementedError

    @abstractmethod
    def send_warning_alert(self, warning):
        """A monitor is UP but needs attention (expiring certificate, slow responses)."""
        raise NotImplementedError

    @abstractmethod
    def send_warning_cleared(self, warning):
        raise NotImplementedError
