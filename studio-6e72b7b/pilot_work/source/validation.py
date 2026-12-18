from datetime import date, datetime

class Invalid(ValueError):
    pass

class EquipmentValidator:
    VALID_STATUSES = {"ACTIVE", "MAINTENANCE", "DECOMMISSIONED"}

    @staticmethod
    def _validate_name(name: str) -> str:
        name = name.strip()
        if not (1 <= len(name) <= 120):
            raise Invalid("name must be 1..120 characters")
        return name

    @staticmethod
    def _validate_description(description: str) -> str:
        if description is None:
            return None
        desc = description.strip()
        if len(desc) > 2000:
            raise Invalid("description must be <= 2000 characters")
        return desc

    @staticmethod
    def _validate_status(status: str) -> str:
        if status not in EquipmentValidator.VALID_STATUSES:
            raise Invalid(f"status must be one of {EquipmentValidator.VALID_STATUSES}")
        return status

    @staticmethod
    def _validate_date(date_str: str) -> str:
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d").date()
        except Exception:
            raise Invalid("date must be YYYY-MM-DD")
        if d > date.today():
            raise Invalid("date must not be in the future")
        return date_str

    @staticmethod
    def _validate_type(maint_type: str) -> str:
        if not (1 <= len(maint_type.strip()) <= 100):
            raise Invalid("maintenance type must be 1..100 characters")
        return maint_type

    @staticmethod
    def _validate_result(result: str) -> str:
        if not (1 <= len(result.strip()) <= 1000):
            raise Invalid("result must be 1..1000 characters")
        return result

    def validate_equipment(self, body: dict) -> dict:
        name = self._validate_name(body["name"])
        description = self._validate_description(body.get("description"))
        status = self._validate_status(body.get("status", "ACTIVE"))
        return {"name": name, "description": description, "status": status}

    def validate_maintenance(self, body: dict) -> dict:
        self._validate_date(body["maintenance_date"])
        description = self._validate_description(body.get("description"))
        maint_type = self._validate_type(body["type"])
        result = self._validate_result(body["result"])
        return {
            "maintenance_date": body["maintenance_date"],
            "description": description,
            "type": maint_type,
            "result": result
        }
