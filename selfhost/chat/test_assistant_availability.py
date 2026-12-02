"""Desktop's pinned §9 availability probe, authenticated device and account scope."""
import test_group_assistant as assistant_tests
from store import uid


class AssistantAvailability(assistant_tests.AssistantFixture):
    device_mode = True

    async def asyncSetUp(self):
        await super().asyncSetUp()
        session = assistant_tests.GroupAssistantDevice.session
        self.owner = session(self, self.owner["actorId"], "device-a")
        self.owner_alt = session(self, self.owner["actorId"], "device-b")
        self.other = session(self, self.other["actorId"], "device-c")

    async def probe(self, ids, *, user=None, name=None, status=200):
        body = {"botIds": ids}
        if name is not None:
            body["deviceName"] = name
        return await self.post("executions/availability", body, user=user, status=status)

    async def test_public_assistant_probe_tracks_the_authenticated_device(self):
        cindy = (await self.assistant())["id"]
        await self.message("First request")
        response = await self.probe([self.bots[0], cindy], name="Owner desktop")
        self.assertEqual(response["items"], [
            {"botId": self.bots[0], "pending": False, "enabled": True},
            {"botId": cindy, "pending": True, "enabled": True}])
        self.assertEqual({x["id"]: x["name"] for x in (await self.snapshot())["assistantComputers"]}
                         ["device-a"], "Owner desktop")
        self.assertFalse((await self.probe([cindy], user=self.other,
                                          name="Other desktop"))["items"][0]["pending"])
        self.assertIsNone(await self.claim(cindy))
        self.assertEqual([row["status"] for row in await self.executions()], ["needs_input"])
        self.assertFalse((await self.probe([cindy]))["items"][0]["pending"])
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-a"})
        self.assertEqual({x["id"]: x["name"] for x in (await self.snapshot())["assistantComputers"]}
                         ["device-a"], "Owner desktop")
        self.assertFalse((await self.probe([cindy], user=self.owner_alt))["items"][0]["pending"])
        self.assertTrue((await self.probe([cindy]))["items"][0]["pending"])
        self.assertIsNone(await self.claim(cindy, user=self.owner_alt))
        await self.complete(await self.claim(cindy), "Done")
        self.assertFalse((await self.probe([cindy]))["items"][0]["pending"])
        await self.probe([self.bots[0], cindy], user=self.other, status=403)

    async def test_probe_skips_jobs_bound_to_another_device(self):
        cindy = (await self.assistant())["id"]
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-b"})
        # B is online: A must not repeatedly probe for B's work.
        await self.probe([cindy], user=self.owner_alt, name="B desktop")
        await self.message("Bound to B")
        self.assertFalse((await self.probe([cindy]))["items"][0]["pending"])
        another = (await self.post("conversations", {
            "operationId": uid(), "kind": "group", "name": "Another room",
            "participants": [self.bots[0]]}, desktop=True))["id"]
        await self.post(f"conversations/{another}/messages",
                        {"operationId": uid(), "content": [{"type": "text", "text": "Bound to A"}]})
        self.assertTrue((await self.probe([cindy]))["items"][0]["pending"])
        claimed = await self.claim(cindy)
        self.assertEqual(claimed["conversation_id"], another)
        self.assertFalse((await self.probe([cindy]))["items"][0]["pending"])
        self.assertTrue((await self.probe([cindy], user=self.owner_alt))["items"][0]["pending"])

    async def test_offline_notice_can_be_triggered_by_desktop_polling_once(self):
        cindy = (await self.assistant())["id"]
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-b"})
        await self.message("Quiet computer")
        def notices(snapshot):
            return [b for row in snapshot["messages"] for b in row["content"]
                    if b.get("data", {}).get("reason") == "offline"]
        self.assertTrue((await self.probe([cindy]))["items"][0]["pending"])
        self.assertEqual(notices(await self.snapshot()), [])
        self.assertIsNone(await self.claim(cindy))
        self.assertEqual(len(notices(await self.snapshot())), 1)
        self.assertFalse((await self.probe([cindy]))["items"][0]["pending"])
        self.assertEqual([row["status"] for row in await self.executions()], ["queued"])
        self.assertTrue((await self.probe([cindy], user=self.owner_alt))["items"][0]["pending"])
        work = await self.claim(cindy, user=self.owner_alt)
        self.assertEqual(work["executor"], {"deviceId": "device-b"})
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId": uid(), "executorId": "worker", "epoch": work["epoch"],
                         "action": "complete", "content": [{"type": "text", "text": "Back online"}]},
                        bot=cindy, user=self.owner_alt)
        self.assertFalse((await self.probe([cindy]))["items"][0]["pending"])
        self.assertEqual(len(notices(await self.snapshot())), 1)
