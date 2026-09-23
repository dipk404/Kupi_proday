class StatusTransitionMixin:
    """Миксин для моделей со статусными переходами.

    Модель должна иметь поле `status` и класс `Status` с атрибутами
    REJECTED, ARCHIVED, PUBLISHED и полем updated_at.
    """

    def reject(self):
        self.status = self.Status.REJECTED
        self.save(update_fields=["status", "updated_at"])

    def archive(self):
        self.status = self.Status.ARCHIVED
        self.save(update_fields=["status", "updated_at"])

    def unarchive(self):
        self.status = self.Status.PUBLISHED
        self.save(update_fields=["status", "updated_at"])
