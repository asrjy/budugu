import unittest
from budugu.model_routing import candidates,quality_passed


def model(name,input_price,output_price):
    return {'id':name,'pricing':{'prompt':input_price,'completion':output_price},
            'supported_parameters':['response_format'],'architecture':{'output_modalities':['text']}}


class ModelRoutingTests(unittest.TestCase):
    def test_only_strictly_cheaper_eligible_and_no_default_activation(self):
        result=candidates([model('primary','.1','.2'),model('more','.2','.1'),model('equal','.1','.2'),
                           model('less','.09','.2')],'primary')
        self.assertEqual([x['id'] for x in result['eligible_candidates']],['less'])
        self.assertIsNone(result['active_alternate'])

    def test_quality_gate_rejects_incorrect_even_if_cheaper(self):
        baseline=[{'correct':True,'schema_valid':True,'cost':.01}]
        self.assertFalse(quality_passed(baseline,[{'correct':False,'schema_valid':True,'cost':.001}]))
        self.assertTrue(quality_passed(baseline,[{'correct':True,'schema_valid':True,'cost':.001}]))
