import os
import unittest

from bson import ObjectId

os.chdir(os.path.dirname(os.path.abspath(__file__)))

import App
from App import app


class UsersOnly:
    """Stands in for MongoRepository: just the users collection, looked up by _id."""
    def __init__(self, ids):
        self.ids = set(ids)

    def read_record(self, collection_name, query):
        if collection_name == "users" and query.get("_id") in self.ids:
            return {"_id": query["_id"], "username": "someone"}
        return None


class SessionLoginTestCase(unittest.TestCase):
    """/login with an existing session cookie only lets it in if its user is still in the database."""

    def setUp(self):
        app.config['TESTING'] = True
        app.config['SECRET_KEY'] = 'test_secret_key'
        self.existing_id = ObjectId()
        self.orig_repo = App.account_service._repository
        App.account_service._repository = UsersOnly([self.existing_id])

    def tearDown(self):
        App.account_service._repository = self.orig_repo

    def login_with_session(self, user_id):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['logged_in_id'] = user_id
        res = client.post('/login', data={'username': '', 'password': ''})
        with client.session_transaction() as sess:
            return res, sess.get('logged_in_id')

    def test_existing_user_stays_logged_in(self):
        res, kept = self.login_with_session(str(self.existing_id))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(kept, str(self.existing_id))

    def test_unknown_user_is_logged_out(self):
        # A cookie from before the users were recreated: signed correctly, but nobody has that ID now
        res, kept = self.login_with_session(str(ObjectId()))
        self.assertEqual(res.status_code, 401)
        self.assertIsNone(kept)

    def test_malformed_id_is_logged_out(self):
        res, kept = self.login_with_session("not-an-object-id")
        self.assertEqual(res.status_code, 401)
        self.assertIsNone(kept)


if __name__ == '__main__':
    unittest.main()
