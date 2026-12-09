"""LOCAL textual protocol regression, using only mocked transport."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_runtime as lr

URL = 'https://www.adafruit.com/product/5888'
TOOLS = [{'type':'function','function':{'name':'find_cheaper_options','parameters':{'type':'object'}}}]
SOURCE = f'## Electronics\n- [NeoRGB]({URL})\n  - LIVE_NOTE_01\n'
ENVELOPE = json.dumps({'name':'find_cheaper_options','arguments':{'product_url':URL,'original_total':11.46}})
FINAL = f'## Electronics\n- [NeoRGB]({URL}) — $4.95 -> $11.46 delivered\n  - LIVE_NOTE_01\n'
FACTS = [{'url':URL,'price_value':4.95,'currency':'USD','availability':'In stock','verification_state':'merchant'}]


class Response:
    def __init__(self, content=None, calls=None):
        self.value = {'choices':[{'finish_reason':'tool_calls' if calls else 'stop',
                                 'message':{'content':content, **({'tool_calls':calls} if calls else {})}}]}
    def read(self):
        return json.dumps(self.value).encode()
    def __enter__(self):
        return self
    def __exit__(self,*args):
        return False


class TextualToolRecoveryTests(unittest.TestCase):
    def chat(self, responses, *, config=None, execute=None):
        sent = []
        def fake(request, **kwargs):
            sent.append(json.loads(request.data))
            return responses.pop(0)
        executor = execute or Mock(return_value='{}')
        with patch.object(lr, 'open_request', side_effect=fake):
            result = lr.run_chat(endpoint='http://localhost:1235/v1/chat/completions',api_key='fixture',model='fixture',
                                 messages=[{'role':'system','content':'Return Markdown.'},{'role':'user','content':SOURCE}],
                                 tools=TOOLS,execute_tool=executor,product_count=1,config=config or lr.RuntimeConfig(),
                                 evidence_records=FACTS)
        return result, sent, executor

    def test_actual_mixed_markdown_json_and_orphan_closing_tag_get_one_correction(self):
        observed = '## Electronics\nKeep the requested quantities and exact product variants.\n\n'+ENVELOPE+'\n</tool_call>\n  - LIVE_NOTE_01\n- [Other](https://example.com/products/other)\n'
        result, sent, execute = self.chat([Response(observed),Response(FINAL)])
        self.assertEqual(result, FINAL.strip())
        self.assertEqual(len(sent),2)
        self.assertEqual(sent[1]['tool_choice'],'none')
        self.assertIn('complete updated Markdown',sent[1]['messages'][-1]['content'])
        self.assertIn('4.95',json.dumps(sent[1]['messages']))
        self.assertIn(URL,json.dumps(sent[1]['messages']))
        self.assertNotIn('</tool_call>',json.dumps(sent[1]['messages']))
        execute.assert_not_called()

    def test_plain_and_fenced_json_envelopes_and_function_call_text_are_detected(self):
        for invalid in (ENVELOPE, '```json\n'+ENVELOPE+'\n```',
                        f'find_cheaper_options(product_url="{URL}", original_total=11.46)',
                        f'functions.find_cheaper_options({ENVELOPE})',
                        '<tool_call>\n'+ENVELOPE+'\n</tool_call>',
                        '<tool_call>'+ENVELOPE+'</tool_call>',
                        '<tool_call>{"name":"search_web","arguments":{}}</tool_call>',
                        json.dumps({'tool_calls':[{'function':{'name':'find_cheaper_options','arguments':'{}'}}]})):
            with self.subTest(invalid=invalid):
                result, sent, execute = self.chat([Response(invalid),Response(FINAL)])
                self.assertEqual(result,FINAL.strip())
                self.assertEqual(len(sent),2)
                self.assertEqual(sent[1]['tool_choice'],'none')
                execute.assert_not_called()

    def test_legitimate_product_json_notes_and_inline_function_references_do_not_trigger(self):
        for legitimate in (json.dumps({'name':'Camera','arguments':{'color':'red'},'url':URL}),
                           SOURCE+'  - Product data: '+ENVELOPE+'\n',
                           SOURCE+'  - Documentation mentions find_cheaper_options(product_url).\n',
                           SOURCE+'  - Printed text includes </tool_call> literally.\n',
                           SOURCE+'  - Quoted protocol: `<tool_call>{"name":"search_web","arguments":{}}</tool_call>`\n',
                           SOURCE+'  - Product JSON:\n    {"name":"Camera","arguments":{"color":"red"}}\n',
                           json.dumps({'name':{'brand':'Camera'},'arguments':{'color':'red'}})):
            with self.subTest(legitimate=legitimate):
                result,sent,execute=self.chat([Response(legitimate)])
                self.assertEqual(result,legitimate.strip())
                self.assertEqual(len(sent),1)
                execute.assert_not_called()

    def test_repeated_textual_protocol_output_is_bounded_and_never_executed(self):
        sent=[]
        execute=Mock()
        def fake(request,**kwargs):
            sent.append(json.loads(request.data))
            return Response(ENVELOPE)
        with patch.object(lr,'open_request',side_effect=fake), self.assertRaises(lr.LocalRuntimeError) as raised:
            lr.run_chat(endpoint='http://localhost:1235/v1/chat/completions',api_key='fixture',model='fixture',
                        messages=[{'role':'user','content':SOURCE}],tools=TOOLS,execute_tool=execute,
                        product_count=1,config=lr.RuntimeConfig())
        self.assertEqual(raised.exception.kind,'protocol')
        self.assertEqual(len(sent),2)
        self.assertEqual(sent[1]['tool_choice'],'none')
        execute.assert_not_called()

    def test_structured_tool_request_after_correction_is_rejected_before_execution(self):
        calls=[{'id':'late','type':'function','function':{'name':'find_cheaper_options','arguments':'{}'}}]
        execute=Mock()
        with self.assertRaises(lr.LocalRuntimeError) as raised:
            self.chat([Response(ENVELOPE),Response(calls=calls)],execute=execute)
        self.assertEqual(raised.exception.kind,'protocol')
        execute.assert_not_called()

    def test_correction_shares_existing_round_budget_and_preserves_collected_facts(self):
        calls=[{'id':'real','type':'function','function':{'name':'find_cheaper_options','arguments':'{}'}}]
        config=lr.RuntimeConfig(tool_calls_per_product=1,max_tool_calls=1,max_history_exchanges=1)
        execute=Mock(return_value=json.dumps({'url':'https://other.example/products/same','price_value':3,'verification_state':'merchant'}))
        result,sent,execute=self.chat([Response(calls=calls),Response(ENVELOPE),Response(FINAL)],config=config,execute=execute)
        self.assertEqual(result,FINAL.strip())
        self.assertEqual(len(sent),3)
        self.assertLessEqual(len(sent),config.max_tool_calls+3)
        self.assertEqual(sent[-1]['tool_choice'],'none')
        self.assertIn('https://other.example/products/same',json.dumps(sent[-1]['messages']))
        self.assertEqual(execute.call_count,1)
        for payload in sent:
            lr.ensure_budget(payload,config)

    def test_tool_free_mode_correction_keeps_optional_tool_fields_absent(self):
        result,sent,execute=self.chat([Response(ENVELOPE),Response(FINAL)],config=lr.RuntimeConfig(tools_enabled=False))
        self.assertEqual(result,FINAL.strip())
        for payload in sent:
            self.assertNotIn('tools',payload)
            self.assertNotIn('tool_choice',payload)
        execute.assert_not_called()


if __name__=='__main__':
    unittest.main()
