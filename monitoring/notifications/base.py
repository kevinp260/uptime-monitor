from abc import ABC, abstractmethod


class NotificationProvider(ABC):
    @abstractmethod
    def send_down_alert(self, incident):
        raise NotImplementedError

    @abstractmethod
    def send_recovery_alert(self, incident):
        raise NotImplementedError
