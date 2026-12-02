"""§9 device binding: a lease belongs to one computer, and a held turn can be cancelled."""
import test_group_assistant as assistant_tests
from store import uid


class AssistantDeviceReview(assistant_tests.AssistantFixture):
    device_mode = True

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.owner = assistant_tests.GroupAssistantDevice.session(self, self.owner["actorId"], "device-a")
        self.owner_alt = assistant_tests.GroupAssistantDevice.session(self, self.owner["actorId"], "device-b")

    async def bind(self, device="device-a"):
        return await self.post(f"conversations/{self.room}/assistant-device",
                               {"operationId": uid(), "deviceId": device})

    async def test_live_lease_is_bound_to_the_claiming_computer(self):
        assistant = await self.assistant()
        await self.bind()
        await self.message("Synthetic device isolation check")
        operation = {"operationId": uid(), "executorId": "worker"}
        work = (await self.post("executions/claim", operation, bot=assistant["id"]))["execution"]
        # Replaying the claim or driving the lease from another computer of the same account is
        # refused: the turn was assigned to the chosen one.
        await self.post("executions/claim", operation, bot=assistant["id"],
                        user=self.owner_alt, status=403)
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId": uid(), "executorId": "worker",
                         "epoch": work["epoch"], "action": "heartbeat"},
                        bot=assistant["id"], user=self.owner_alt, status=403)
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId": uid(), "executorId": "worker",
                         "epoch": work["epoch"], "action": "heartbeat"},
                        bot=assistant["id"])
        await self.complete(work, "Done on the chosen computer.")

    async def test_a_turn_waiting_for_a_computer_can_be_cancelled(self):
        assistant = await self.assistant()
        await self.message("Synthetic waiting request")
        self.assertIsNone(await self.claim(assistant["id"]))
        row, = await self.executions()
        self.assertEqual(row["status"], "needs_input")
        # A never-started turn has no lease; stopping it must cancel it instead of parking it
        # in `stopping` where nothing would settle it.
        stopped = await self.post(f"conversations/{self.room}/executions/{row['id']}/control",
                                  {"operationId": uid(), "action": "stop"})
        self.assertEqual(stopped["execution"]["status"], "cancelled")
        # Choosing a computer afterwards does not revive the cancelled request.
        await self.bind()
        self.assertIsNone(await self.claim(assistant["id"]))
