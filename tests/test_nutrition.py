import unittest
from unittest.mock import patch

from budugu.clients import OpenRouter, RemoteError
from budugu.nutrition import calculate_portions, lookup_food_nutrition, lookup_usda


class NutritionTests(unittest.TestCase):
    @patch('budugu.nutrition.requests.get')
    def test_usda_reference_and_portion(self, get):
        get.return_value.json.return_value = {'foods':[
            {'description':'Brand A','dataType':'Branded'},
            {'description':'Cooked rice','dataType':'Foundation','fdcId':123,
             'foodNutrients':[{'nutrientId':number,'unitName':unit,'value':value}
                              for number,unit,value in [(2047,'KCAL',130),(1003,'G',2.7),
                                                        (1005,'G',28),(1004,'G',0.3)]]},
        ]}
        self.addCleanup(lookup_usda.cache_clear)
        result, = lookup_food_nutrition('cooked rice')['matches']
        self.assertEqual(result['source'],'https://fdc.nal.usda.gov/food-details/123/nutrients')
        self.assertEqual(result['reference_amount'],100)
        self.assertEqual(calculate_portions([{**result,'amount':125}])['totals'],
                         {'kcal':162.5,'protein':3.38,'carbs':35.0,'fat':0.38})
        self.assertEqual(lookup_food_nutrition(' Cooked  rice ')['matches'],[result])
        get.assert_called_once()

    def test_combines_parts_before_rounding(self):
        sample = {'food':'sample','reference_amount':100,'amount':1,'unit':'g',
                  'kcal':100,'protein':0.2,'carbs':2,'fat':0}
        self.assertEqual(calculate_portions([sample]*3)['totals'],
                         {'kcal':3.0,'protein':0.01,'carbs':0.06,'fat':0.0})

    def test_fiber_is_optional_and_summed_only_when_all_sources_have_it(self):
        item = {'food':'sample','reference_amount':100,'amount':50,'unit':'g',
                'kcal':70,'protein':2,'carbs':14,'fat':1,'fiber':4}
        self.assertEqual(calculate_portions([item,item])['totals']['fiber'],4)
        unknown = {key:value for key,value in item.items() if key!='fiber'}
        self.assertNotIn('fiber',calculate_portions([item,unknown])['totals'])

    def test_rejects_unknown_or_invalid_portion(self):
        with self.assertRaises(ValueError):
            calculate_portions([{'food':'rice','unit':'g','amount':float('inf')}])

    def test_matching_dimensions_convert_but_weight_and_volume_do_not(self):
        item = {'food':'rice','amount':0.125,'unit':'kg','reference_amount':100,
                'reference_unit':'g','kcal':130,'protein':2.7,'carbs':28,'fat':0.3}
        self.assertEqual(calculate_portions([item])['totals']['kcal'],162.5)
        with self.assertRaisesRegex(ValueError,'Cannot scale g to ml'):
            calculate_portions([{**item,'unit':'ml'}])

    def test_rounds_once_at_the_requested_precision(self):
        item = {'food':'sample','amount':1,'unit':'g','reference_amount':1,
                'kcal':1.449,'protein':0,'carbs':0,'fat':0,'fiber':0}
        self.assertEqual(calculate_portions([item],places=1)['totals']['kcal'],1.4)
        optional = {**item,'amount':0,'fiber':None}
        self.assertEqual(calculate_portions([item,optional])['totals']['fiber'],0)


class WebSearchTests(unittest.TestCase):
    def setUp(self):
        self.client = OpenRouter('test',':memory:')
        self.addCleanup(self.client.db.close)
        self.addCleanup(self.client.session.close)

    def test_requires_citations_and_charges_actual_search_usage(self):
        fake = {'usage':{'cost':0.002,'server_tool_use_details':{'web_search_requests':1}},
                'choices':[{'message':{'content':'From the agency.','annotations':[
                    {'type':'url_citation','url_citation':{'url':'https://example.org/agency','title':'Agency'}},
                    {'type':'url_citation','url':'https://example.org/agency'},
                    {'type':'url_citation','url':'javascript:alert(1)'},
                ]}}]}
        with patch.object(self.client.session,'post') as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = fake
            result = self.client.search('2026-12','What does the agency say?',[])
            self.assertEqual(result['sources'],[{'url':'https://example.org/agency','title':'Agency','excerpt':''}])
            config = post.call_args.kwargs['json']['tools'][0]
            self.assertEqual(config['type'],'openrouter:web_search')
            self.assertEqual(config['parameters']['max_uses'],2)
            self.assertEqual(self.client.used('2026-12'),2000)
            fake['usage']['server_tool_use_details']['web_search_requests'] = 0
            with self.assertRaises(RemoteError):
                self.client.search('2026-12','What does the agency say?',[])
            self.assertEqual(self.client.used('2026-12'),4000)
