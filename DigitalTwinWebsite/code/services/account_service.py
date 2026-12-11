import bcrypt
from bson import ObjectId
from bson.errors import InvalidId
from repository.mongo_repository import MongoRepository
from services.logger_service import LoggerService


def _password_bytes(password):
    # bcrypt only uses the first 72 bytes. bcrypt < 5 cut longer passwords silently, bcrypt 5 raises ValueError:
    # cut them here so hashes made before the upgrade still match and long passwords don't turn into a 500.
    return password.encode("utf-8")[:72]


class AccountService:
    def __init__(self, repository: MongoRepository):
        self._collection_name = "users"
        self._repository = repository

    def find_user_id(self, name, password):
        """
        Finds the user by their login name and checks the password.
        Returns the user's ID if credentials are correct, None otherwise.
        """
        # Fetch the user by login name
        user = self._repository.read_record(self._collection_name, {"username": name})
        if user:
            # Check if the password matches the stored hash
            if bcrypt.checkpw(_password_bytes(password), user["password"]):
                return user["_id"]
        return None

    def register_new_user(self, name, password):
        """
        Registers a new user with a hashed password.
        Returns True if successful, None if the user already exists.
        """
        # Check if the user already exists
        if self.check_existing_user(name):
            return None  # User already exists

        # Hash the password and prepare the user data
        hashed_password = bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt())
        register_data = {
            "username": name,
            "password": hashed_password
        }

        # Insert the user into the database
        inserted_id = self._repository.create_record(self._collection_name, register_data)
        return inserted_id is not None

    def check_existing_user(self, name):
        """
        Checks if a user with the given login name already exists.
        Returns True if the user exists, False otherwise.
        """
        # Use read_record to check for existence
        user = self._repository.read_record(self._collection_name, {"username": name})
        return user is not None

    def check_session_user(self, user_id):
        """
        Checks that the user ID kept in a session cookie still names a user in the database.
        A cookie outlives the database it was issued for (SECRET_KEY stays the same): after the users were
        recreated or restored under new IDs it would log in someone who owns no projects.
        Returns 200 if the user exists, 401 if not, 500 if the database can't be asked.
        """
        try:
            key = ObjectId(user_id)
        except (InvalidId, TypeError):
            return 401
        try:
            user = self._repository.read_record(self._collection_name, {"_id": key})
        except Exception:
            LoggerService.exception("Session check failed")
            return 500
        return 200 if user else 401

    def try_login(self, sess, name, password):
        try:
            user_id = self.find_user_id(name, password)
            if user_id is not None:
                return 201, str(user_id)
            else:
                return 401, None # Unauthorized - User not found or invalid credentials
        except Exception:
            LoggerService.exception("Login failed with an error")
            return 500, None

    def try_register(self, name, password):
        try:
            if not self.check_existing_user(name):
                if self.register_new_user(name, password) == True:
                    return 201, None
                else:
                    LoggerService.error("Register: the new user was not saved")
                    return 500, None
            else:
                return 409, None
        except Exception:
            LoggerService.exception("Register failed with an error")
            return 500, None
