"""Group capability authorization: two people, one partner, real HTTP and SQLite.

The original matrix for D02-02 asks for allow, deny, expiry, revoke-then-retry and a
group-visible result consistent with the grant. This test drives the real group access
settings, the real file-tool route and the real message timeline; only the two accounts,
the partner and the file manifest are fixtures.
"""

import os
import unittest

from store import digest, uid
import test_delivery as delivery
import test_recruitment as existing


@unittest.skipUnless(
    os.name == "posix", "A private POSIX directory is required on the chat server"
)
class CapabilityAuthorizationTest(unittest.IsolatedAsyncioTestCase):
    peer = existing.RecruitmentTests
    bot = delivery.DeliveryTest.bot
    new_room = delivery.DeliveryTest.new_room
    api = delivery.DeliveryTest.api
    claim = delivery.DeliveryTest.claim
    trigger = delivery.DeliveryTest.trigger
    assignment = delivery.DeliveryTest.assignment
    do_recruit = delivery.DeliveryTest.do_recruit
    finish = delivery.DeliveryTest.finish
    call = delivery.DeliveryTest.call

    async def asyncSetUp(self):
        await delivery.DeliveryTest.asyncSetUp(self)
        self.second = self.store.create_user("Synthetic member")
        with self.store.transaction(True):
            self.store.db.execute("INSERT INTO members VALUES(?,?,'member')",
                                  (self.room, self.second["actorId"]))
        self.partner = self.job["bot_id"]
        self._tools()

    def _access(self, value):
        current, revision = self.store.access(self.room, self.partner)
        if current != value:
            with self.store.transaction(True):
                self.store.set_bot_access(self.room, self.owner, self.partner, {
                    "operationId": uid(), "actorId": self.partner,
                    "access": value, "expectedRevision": revision})
        return self.store.access(self.room, self.partner)

    def _tools(self):
        return self._access("tools")

    async def read_messages(self, token):
        response = await self.client.get(
            "/v1/conversations/" + self.room + "/messages?limit=50",
            headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status, 200, await response.text())
        return await response.json()

    async def read_executions(self, token):
        response = await self.client.get(
            "/v1/conversations/" + self.room + "/executions",
            headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status, 200, await response.text())
        return await response.json()

    async def notices(self, token=None):
        page = await self.read_messages(token or self.owner_token)
        found = []
        suffix = "could not run this tool: group authorization has expired or does not allow this action."
        for message in page:
            if message.get("authorId") != self.partner:
                continue
            blocks = message.get("content", [])
            if len(blocks) == 1 and blocks[0].get("type") == "text" \
                    and blocks[0].get("text", "").endswith(suffix):
                found.append({"message": message, "text": blocks[0]["text"],
                              "code": "GROUP_AUTHORIZATION_REQUIRED"})
        return found

    async def test_allow_deny_revoke_retry_and_two_people(self):
        # Deny tools while chat stays allowed: the call is refused and the group sees why.
        self._access("chat")
        await self.call("list_files", {}, status=403)
        page = await self.notices()
        self.assertEqual([item["code"] for item in page],
                         ["GROUP_AUTHORIZATION_REQUIRED"])
        notice = page[0]["message"]
        self.assertEqual(notice["author"]["kind"], "bot")
        self.assertIn(self.store.actor(self.partner)["name"], page[0]["text"])
        # The other member reads the same notice; they cannot change the owner's grant.
        self.assertEqual(len(await self.notices(self.second["token"])), 1)
        denied = await self.client.post(
            "/v1/conversations/" + self.room + "/bot-access",
            headers={"Authorization": "Bearer " + self.second["token"]},
            json={"operationId": uid(), "actorId": self.partner, "access": "tools",
                  "expectedRevision": 2})
        self.assertEqual(denied.status, 403, await denied.text())
        # A repeated denial in the same attempt reuses the notice instead of stacking.
        await self.call("list_files", {}, status=403)
        self.assertEqual(len(await self.notices()), 1)
        # Allow: the same running attempt may now use its declared tools.
        self._access("tools")
        listed = await self.call("list_files", {})
        self.assertEqual([row["name"] for row in listed["files"]], ["index.html"])
        # The partner reports the result to the group; both people see it.
        await self.finish(self.token, self.job, "index.html is available")
        for token in (self.owner_token, self.second["token"]):
            page = await self.read_messages(token)
            self.assertTrue(any(message.get("content") == [
                {"type": "text", "text": "index.html is available"}] for message in page))

    async def test_revoke_cancels_and_a_restored_retry_is_a_new_decision(self):
        self._access("chat")
        await self.call("list_files", {}, status=403)
        self.assertEqual(len(await self.notices()), 1)
        # Revoke: the running attempt is cancelled, not merely labelled.
        self._access("none")
        row = next(item for item in await self.read_executions(self.owner_token)
                   if item["id"] == self.job["id"])
        self.assertEqual(row["status"], "cancelled")
        await self.call("list_files", {}, status=409)
        self.assertEqual(len(await self.notices()), 1)
        # Restore chat: a retried mention creates fresh work; tools are still denied.
        self._access("chat")
        with self.store.transaction(True):
            self.store.post(self.room, self.second["actorId"], {
                "operationId": uid(),
                "content": [{"type": "text", "text": "Retry the file task"}],
                "mentions": [self.partner]})
        retry = await self.claim(self.token)
        self.assertIsNotNone(retry)
        retry_body = {"executorId": "worker", "epoch": retry["epoch"],
                      "operationId": uid(), "tool": "list_files", "arguments": {}}
        await self.api(self.token, "runner/executions/" + retry["id"] + "/files",
                       retry_body, status=403)
        self.assertEqual(len(await self.notices()), 2)
        # Allow tools and retry the new attempt: the group sees the result.
        self._access("tools")
        listed = await self.api(self.token,
                                "runner/executions/" + retry["id"] + "/files",
                                {**retry_body, "operationId": uid()})
        self.assertEqual([row["name"] for row in listed["files"]], ["index.html"])

    async def test_expired_runner_credential_is_refused_without_a_notice(self):
        self._access("tools")
        listed = await self.call("list_files", {})
        self.assertEqual([row["name"] for row in listed["files"]], ["index.html"])
        # Expire the real runner grant behind this token; the next action is unauthenticated.
        self.store.db.execute("UPDATE runner_grants SET expires=0 WHERE token_hash=?",
                              (digest(self.token),))
        await self.call("list_files", {}, status=401)
        # Expiry is not a group decision: no authorization notice is invented for it.
        self.assertEqual(await self.notices(), [])
