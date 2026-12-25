"""
MongoDB Database Manager for Automated Attendance System.
Provides the same interface as the SQLite DatabaseManager using PyMongo.
Automatically used when the MONGODB_URI environment variable is set.
"""

import datetime
import hashlib
import hmac
import secrets
from typing import List, Dict, Optional, Tuple, Any

import numpy as np
from bson.binary import Binary
from pymongo import MongoClient, ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

import config


class MongoDatabaseManager:
    """Manages all interactions with MongoDB collections for the attendance system."""

    def __init__(self, mongo_uri: Optional[str] = None, db_name: Optional[str] = None):
        self.mongo_uri = mongo_uri or getattr(config, "MONGODB_URI", "")
        self.db_name = db_name or getattr(config, "MONGODB_DB_NAME", "attendance_db")
        if not self.mongo_uri:
            raise ValueError("MONGODB_URI is required to initialize MongoDatabaseManager.")

        self.client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=10000)
        self.db = self.client[self.db_name]

        self.students = self.db["students"]
        self.face_embeddings = self.db["face_embeddings"]
        self.attendance = self.db["attendance"]
        self.admins = self.db["admins"]
        self.system_settings = self.db["system_settings"]
        self.counters = self.db["counters"]

        self.initialize_database()

    def _next_sequence(self, name: str) -> int:
        doc = self.counters.find_one_and_update(
            {"_id": name},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc["seq"])

    @staticmethod
    def _clean(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not doc:
            return None
        doc = dict(doc)
        doc.pop("_id", None)
        return doc

    def initialize_database(self) -> None:
        """Create indexes and seed default admin & settings if not present."""
        self.students.create_index([("student_id", ASCENDING)], unique=True)
        self.face_embeddings.create_index([("student_id", ASCENDING)])
        self.attendance.create_index(
            [("student_id", ASCENDING), ("attendance_date", ASCENDING)], unique=True
        )
        self.attendance.create_index([("attendance_date", ASCENDING)])
        self.admins.create_index([("username", ASCENDING)], unique=True)
        self.system_settings.create_index([("setting_key", ASCENDING)], unique=True)

        # Initialize default admin if no admin exists
        if self.admins.count_documents({}) == 0:
            default_user = "admin"
            default_pass = "admin123"
            salt = secrets.token_hex(16)
            p_hash = hashlib.pbkdf2_hmac(
                "sha256", default_pass.encode("utf-8"), salt.encode("utf-8"), 100000
            ).hex()
            created = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.admins.insert_one(
                {
                    "admin_id": self._next_sequence("admin_id"),
                    "username": default_user,
                    "password_hash": p_hash,
                    "salt": salt,
                    "full_name": "System Administrator",
                    "created_at": created,
                }
            )

        # Initialize default system settings if not present
        default_settings = [
            ("euclidean_threshold", str(config.EUCLIDEAN_THRESHOLD)),
            ("cosine_threshold", str(config.COSINE_THRESHOLD)),
            ("ambiguity_margin", str(config.AMBIGUITY_MARGIN)),
            ("default_detector", str(config.DEFAULT_DETECTOR)),
            ("matching_metric", str(config.DEFAULT_MATCHING_METRIC)),
        ]
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for key, val in default_settings:
            self.system_settings.update_one(
                {"setting_key": key},
                {"$setOnInsert": {"setting_key": key, "setting_value": val, "updated_at": now}},
                upsert=True,
            )

    # ==========================================
    # Student Operations
    # ==========================================

    def register_student(
        self,
        student_id: str,
        student_name: str,
        department: Optional[str] = None,
        year: Optional[str] = None,
        registration_date: Optional[str] = None,
    ) -> bool:
        if not registration_date:
            registration_date = datetime.date.today().isoformat()
        try:
            self.students.insert_one(
                {
                    "student_id": str(student_id).strip(),
                    "student_name": str(student_name).strip(),
                    "department": str(department).strip() if department else None,
                    "year": str(year).strip() if year else None,
                    "registration_date": registration_date,
                }
            )
            return True
        except DuplicateKeyError:
            return False

    def student_exists(self, student_id: str) -> bool:
        return self.students.find_one({"student_id": str(student_id).strip()}, {"_id": 1}) is not None

    def get_student(self, student_id: str) -> Optional[Dict[str, Any]]:
        doc = self.students.find_one({"student_id": str(student_id).strip()})
        return self._clean(doc)

    def get_all_students(self) -> List[Dict[str, Any]]:
        cursor = self.students.find().sort("student_id", ASCENDING)
        return [self._clean(doc) for doc in cursor]

    def update_student(
        self,
        student_id: str,
        student_name: str,
        department: Optional[str] = None,
        year: Optional[str] = None,
    ) -> bool:
        result = self.students.update_one(
            {"student_id": str(student_id).strip()},
            {
                "$set": {
                    "student_name": str(student_name).strip(),
                    "department": str(department).strip() if department else None,
                    "year": str(year).strip() if year else None,
                }
            },
        )
        return result.matched_count > 0

    def delete_student(self, student_id: str) -> bool:
        sid = str(student_id).strip()
        result = self.students.delete_one({"student_id": sid})
        if result.deleted_count > 0:
            self.face_embeddings.delete_many({"student_id": sid})
            self.attendance.delete_many({"student_id": sid})
            return True
        return False

    # ==========================================
    # Face Embedding Operations
    # ==========================================

    def add_embedding(self, student_id: str, embedding: np.ndarray) -> bool:
        if not isinstance(embedding, np.ndarray):
            embedding = np.array(embedding, dtype=np.float32)
        else:
            embedding = embedding.astype(np.float32)

        raw_bytes = embedding.tobytes()
        created_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            self.face_embeddings.insert_one(
                {
                    "embedding_id": self._next_sequence("embedding_id"),
                    "student_id": str(student_id).strip(),
                    "embedding_data": Binary(raw_bytes),
                    "created_at": created_at,
                }
            )
            return True
        except PyMongoError as e:
            print(f"[Error saving embedding to MongoDB]: {e}")
            return False

    def get_embeddings_for_student(self, student_id: str) -> List[np.ndarray]:
        cursor = self.face_embeddings.find(
            {"student_id": str(student_id).strip()}, {"embedding_data": 1}
        )
        return [np.frombuffer(doc["embedding_data"], dtype=np.float32) for doc in cursor]

    def get_all_embeddings(self) -> List[Dict[str, Any]]:
        students_map = {
            s["student_id"]: s["student_name"]
            for s in self.students.find({}, {"student_id": 1, "student_name": 1})
        }
        records = []
        for doc in self.face_embeddings.find().sort("student_id", ASCENDING):
            sid = doc["student_id"]
            if sid not in students_map:
                continue
            arr = np.frombuffer(doc["embedding_data"], dtype=np.float32)
            records.append(
                {
                    "embedding_id": doc.get("embedding_id"),
                    "student_id": sid,
                    "student_name": students_map[sid],
                    "embedding": arr,
                }
            )
        return records

    def get_embedding_count(self, student_id: Optional[str] = None) -> int:
        if student_id:
            return self.face_embeddings.count_documents({"student_id": str(student_id).strip()})
        return self.face_embeddings.count_documents({})

    # ==========================================
    # Attendance Operations
    # ==========================================

    def mark_attendance(
        self,
        student_id: str,
        attendance_date: Optional[str] = None,
        attendance_time: Optional[str] = None,
        status: str = "PRESENT",
        matching_distance: Optional[float] = None,
    ) -> Tuple[bool, str]:
        now = datetime.datetime.now()
        if not attendance_date:
            attendance_date = now.strftime("%Y-%m-%d")
        if not attendance_time:
            attendance_time = now.strftime("%H:%M:%S")

        try:
            self.attendance.insert_one(
                {
                    "attendance_id": self._next_sequence("attendance_id"),
                    "student_id": str(student_id).strip(),
                    "attendance_date": attendance_date,
                    "attendance_time": attendance_time,
                    "status": status,
                    "matching_distance": matching_distance,
                }
            )
            return True, "Attendance marked successfully."
        except DuplicateKeyError:
            return False, f"Attendance already marked for student {student_id} on {attendance_date}."
        except PyMongoError as e:
            return False, f"Database error while marking attendance: {e}"

    def is_attendance_marked(self, student_id: str, attendance_date: Optional[str] = None) -> bool:
        if not attendance_date:
            attendance_date = datetime.date.today().isoformat()
        return (
            self.attendance.find_one(
                {"student_id": str(student_id).strip(), "attendance_date": attendance_date},
                {"_id": 1},
            )
            is not None
        )

    def _enrich_attendance_docs(self, docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        students_map = {
            s["student_id"]: s
            for s in self.students.find({}, {"_id": 0})
        }
        enriched = []
        for doc in docs:
            sid = doc.get("student_id")
            student = students_map.get(sid)
            if not student:
                continue
            enriched.append(
                {
                    "attendance_id": doc.get("attendance_id"),
                    "student_id": sid,
                    "student_name": student.get("student_name"),
                    "department": student.get("department"),
                    "year": student.get("year"),
                    "attendance_date": doc.get("attendance_date"),
                    "attendance_time": doc.get("attendance_time"),
                    "status": doc.get("status"),
                    "matching_distance": doc.get("matching_distance"),
                }
            )
        return enriched

    def get_attendance_by_date(self, attendance_date: str) -> List[Dict[str, Any]]:
        docs = list(
            self.attendance.find({"attendance_date": attendance_date}).sort("attendance_time", ASCENDING)
        )
        return self._enrich_attendance_docs(docs)

    def get_attendance_by_student(self, student_id: str) -> List[Dict[str, Any]]:
        docs = list(
            self.attendance.find({"student_id": str(student_id).strip()}).sort(
                [("attendance_date", DESCENDING), ("attendance_time", DESCENDING)]
            )
        )
        return self._enrich_attendance_docs(docs)

    def get_all_attendance(self) -> List[Dict[str, Any]]:
        docs = list(
            self.attendance.find().sort(
                [("attendance_date", DESCENDING), ("attendance_time", DESCENDING)]
            )
        )
        return self._enrich_attendance_docs(docs)

    def get_today_attendance(self) -> List[Dict[str, Any]]:
        today = datetime.date.today().isoformat()
        return self.get_attendance_by_date(today)

    def get_distinct_attendance_dates(self) -> List[str]:
        dates = self.attendance.distinct("attendance_date")
        return sorted(dates, reverse=True)

    # ==========================================
    # Authentication & Admin Operations
    # ==========================================

    def verify_admin_password(self, username: str, password: str) -> Optional[Dict[str, Any]]:
        doc = self.admins.find_one({"username": str(username).strip()})
        if not doc:
            return None

        stored_hash = doc["password_hash"]
        salt = doc["salt"]
        computed_hash = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000
        ).hex()

        if hmac.compare_digest(stored_hash, computed_hash):
            return {
                "admin_id": doc.get("admin_id"),
                "username": doc["username"],
                "full_name": doc.get("full_name"),
                "created_at": doc.get("created_at"),
            }
        return None

    def change_admin_password(
        self, username: str, old_password: str, new_password: str
    ) -> Tuple[bool, str]:
        admin = self.verify_admin_password(username, old_password)
        if not admin:
            return False, "Invalid current password."

        new_salt = secrets.token_hex(16)
        new_hash = hashlib.pbkdf2_hmac(
            "sha256", new_password.encode("utf-8"), new_salt.encode("utf-8"), 100000
        ).hex()

        self.admins.update_one(
            {"username": username},
            {"$set": {"password_hash": new_hash, "salt": new_salt}},
        )
        return True, "Password updated successfully."

    # ==========================================
    # System Settings Operations
    # ==========================================

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        doc = self.system_settings.find_one({"setting_key": key})
        return doc["setting_value"] if doc else default

    def set_setting(self, key: str, value: str) -> None:
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.system_settings.update_one(
            {"setting_key": key},
            {"$set": {"setting_value": str(value), "updated_at": now}},
            upsert=True,
        )

    def get_all_settings(self) -> Dict[str, str]:
        return {
            doc["setting_key"]: doc["setting_value"]
            for doc in self.system_settings.find({}, {"_id": 0})
        }

    # ==========================================
    # Filtered Attendance & Analytics Operations
    # ==========================================

    def get_filtered_attendance(
        self,
        target_date: Optional[str] = None,
        student_id: Optional[str] = None,
        department: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {}
        if target_date:
            query["attendance_date"] = target_date
        if student_id:
            query["student_id"] = student_id
        if status:
            query["status"] = status

        docs = list(
            self.attendance.find(query).sort(
                [("attendance_date", DESCENDING), ("attendance_time", DESCENDING)]
            )
        )
        records = self._enrich_attendance_docs(docs)

        if department:
            records = [r for r in records if r.get("department") == department]
        if search:
            q = search.lower()
            records = [
                r
                for r in records
                if q in (r.get("student_name") or "").lower()
                or q in (r.get("student_id") or "").lower()
            ]
        return records

    def get_dashboard_analytics(self) -> Dict[str, Any]:
        today = datetime.date.today().isoformat()
        all_students = self.get_all_students()
        total_students = len(all_students)

        today_records = self.get_attendance_by_date(today)
        present_sids = {r["student_id"] for r in today_records}
        present_count = len(present_sids)
        absent_count = max(0, total_students - present_count)
        today_percentage = (
            round((present_count / total_students) * 100, 1) if total_students > 0 else 0.0
        )

        all_records = self.get_all_attendance()
        total_attendance_records = len(all_records)

        daily_trends = []
        for i in range(6, -1, -1):
            day_d = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
            day_records = self.get_attendance_by_date(day_d)
            day_present = len({r["student_id"] for r in day_records})
            day_absent = max(0, total_students - day_present)
            day_pct = round((day_present / total_students * 100), 1) if total_students > 0 else 0.0
            daily_trends.append(
                {
                    "date": day_d,
                    "day_name": datetime.date.fromisoformat(day_d).strftime("%a"),
                    "present": day_present,
                    "absent": day_absent,
                    "percentage": day_pct,
                }
            )

        dept_map: Dict[str, Dict[str, int]] = {}
        for s in all_students:
            dept = s.get("department") or "General"
            if dept not in dept_map:
                dept_map[dept] = {"total": 0, "present": 0}
            dept_map[dept]["total"] += 1
            if s["student_id"] in present_sids:
                dept_map[dept]["present"] += 1

        department_stats = [
            {
                "department": dept,
                "total": info["total"],
                "present": info["present"],
                "absent": info["total"] - info["present"],
                "rate": round((info["present"] / info["total"]) * 100, 1) if info["total"] > 0 else 0.0,
            }
            for dept, info in dept_map.items()
        ]

        return {
            "total_students": total_students,
            "present_today": present_count,
            "absent_today": absent_count,
            "today_percentage": today_percentage,
            "total_attendance_records": total_attendance_records,
            "today_date": today,
            "daily_trends": daily_trends,
            "department_stats": department_stats,
            "recent_records": all_records[:8],
        }
