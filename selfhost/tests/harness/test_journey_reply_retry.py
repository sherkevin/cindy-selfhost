"""Fault-injection for the text-only durability test, no external model call."""
import unittest
from pathlib import Path
from unittest.mock import patch
import journey_worker as w
from model_adapters import structured_reply, ReplyFormatError, QuotaError

class RetryTests(unittest.TestCase):
    config = {"project_files": False}
    prompt = "same bounded task"
    def run_turn(self, effects, config=None, pulse=lambda: None):
        records=[]
        with patch.object(w, 'native_turn', side_effect=effects) as m:
            try:
                return w.text_turn_with_retry(config if config is not None else self.config, Path('.'), self.prompt, pulse, lambda a,b:records.append((a,b))), m.call_count, records
            finally:
                self.calls=m.call_count;self.records=records
                for call in m.call_args_list:
                    self.assertIsNone(call.args[2]);self.assertEqual(call.args[3],self.prompt)
    def test_malformed_then_valid(self):
        result,calls,records=self.run_turn([ReplyFormatError('malformed'),('valid',{'text':'JOURNEY_MODEL_V1','mentions':[]})]);self.assertEqual((result[0],result[2],calls,records),('valid',2,2,[(1,True)]))
    def test_repeated_malformed_fails(self):
        with self.assertRaises(ReplyFormatError): self.run_turn([ReplyFormatError('bad')]*3)
        self.assertEqual(self.calls,3);self.assertEqual(self.records,[(1,True),(2,True),(3,False)])
    def test_unexpected_mentions_not_accepted(self):
        result,calls,records=self.run_turn([('bad',{'text':'text','mentions':['other']}),('good',{'text':'text','mentions':[]})]);self.assertEqual((calls,result[0]),(2,'good'))
    def test_identity_and_quota_never_retried(self):
        for error in (RuntimeError('Claude session or model mismatch'),QuotaError()):
            with self.assertRaises(type(error)):self.run_turn([error])
            self.assertEqual(self.calls,1);self.assertEqual(self.records,[])
    def test_lost_lease_stops_before_call(self):
        def pulse():raise RuntimeError('lost lease')
        with self.assertRaises(RuntimeError):self.run_turn([],pulse=pulse)
        self.assertEqual(self.calls,0)
    def test_tools_never_retried(self):
        with self.assertRaises(ValueError):self.run_turn([],config={'project_files':True})
        self.assertEqual(self.calls,0)
    def test_parser_rejects_trailing_or_missing_fields(self):
        for raw in ('{"text":"bad","mentions":[]} trailing','{"text":"missing"}'):
            with self.assertRaises(ValueError):structured_reply(raw)

if __name__=='__main__':unittest.main(verbosity=2)
