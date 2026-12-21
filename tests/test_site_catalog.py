"""Offline admission, persistence, cancellation and pinned-transport checks."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from email.message import Message
import itertools, json, os
from pathlib import Path
import socket, sqlite3, sys, tempfile, threading, time, types, unittest
from unittest.mock import Mock, patch, ANY
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import marketplace_library as library
import site_catalog as catalog
URL = 'https://merchant-alpha.com/products/floss'
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]


def product(url=URL, **changes):
    offer = dict(changes.pop('offer', {'@type':'Offer','price':'12.50','priceCurrency':'USD'}))
    cart = changes.pop('cart', '<button>Add to cart</button>')
    canonical = changes.pop('canonical', url)
    data = {'@type':'Product','name':'Mint dental floss','url':url,'offers':offer, **changes}
    html = '<head><title>Mint dental floss</title><link rel="canonical" href="'+canonical+'"><script type="application/ld+json">'+json.dumps(data)+'</script></head><body>'+cart+'</body>'
    return dict(url=url,html=html,status=200,content_type='text/html')


class Fixtures(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'private'/'sites.sqlite'
        self.addCleanup(patch.stopall)
        patch.dict(os.environ,{'WISHLIST_SITE_CATALOG_DB':str(self.path)}).start()
        patch.object(library,'load',return_value=[]).start()
        patch.object(catalog.socket,'getaddrinfo',side_effect=AssertionError('real DNS forbidden')).start()
        patch.object(catalog.socket,'socket',side_effect=AssertionError('real network forbidden')).start()
        patch.object(catalog,'_duckduckgo_blocked',return_value=False).start()
        patch.object(catalog,'_CATALOG_MIN_INTERVAL',0).start()
        catalog.reset_catalog_cooldown()
        catalog.clear_dns_cache()
        self.addCleanup(catalog.reset_catalog_cooldown)
        self.addCleanup(catalog.clear_dns_cache)
        self.note_ddg_blocked=Mock()
        patch.object(catalog,'_note_duckduckgo_blocked',self.note_ddg_blocked).start()
    def discover(self,reply=None,**kw):
        return catalog.discover_once(path=self.path,
            search=kw.pop('search',lambda q,n:[{'url':URL}]),
            fetch=kw.pop('fetch',lambda u,**k:reply or product(u)),**kw)
    def budget(self): return catalog._Budget(lambda:False,2)


class CatalogTests(Fixtures):
    def test_import_and_missing_reads_are_read_only_and_sources_do_not_recurse(self):
        with patch.object(library,'load',side_effect=AssertionError('recursive load')):
            self.assertEqual(catalog.sources(self.path),[])
        self.assertEqual(catalog.stats(self.path)['new_sites'],0)
        self.assertFalse(self.path.parent.exists())
        text=Path(catalog.__file__).read_text(); module=types.ModuleType('catalog_import_fixture')
        with patch('builtins.open',side_effect=AssertionError('startup file I/O')),patch.object(sqlite3,'connect',side_effect=AssertionError('startup DB I/O')),patch.object(threading.Thread,'start',side_effect=AssertionError('startup thread')):
            exec(compile(text,catalog.__file__,'exec'),module.__dict__)
        self.assertFalse(self.path.parent.exists())

    def test_valid_page_persists_evidence_categories_timestamp_and_only_once(self):
        events=[]; report=self.discover(progress=events.append)
        self.assertEqual((report['status'],report['added'],report['checked']),('completed',1,1))
        source=catalog.sources(self.path)[0]
        self.assertEqual((source.host,source.evidence),('merchant-alpha.com','PAGE'))
        self.assertIn('personal care',source.category_tokens); self.assertIn(URL,source.notes)
        self.assertEqual(source.markets,'USD; shipping unverified')
        self.assertTrue(all(set(e)=={'stage','candidates','checked','added','skipped'} for e in events))
        with closing(sqlite3.connect(self.path)) as db, db: before=db.execute('SELECT added_utc,evidence_url,status FROM sites').fetchone()
        fetch=Mock(); self.assertEqual(self.discover(fetch=fetch)['added'],0); fetch.assert_not_called()
        with closing(sqlite3.connect(self.path)) as db, db:self.assertEqual(db.execute('SELECT added_utc,evidence_url,status FROM sites').fetchone(),before)
        with patch.object(library,'load',side_effect=AssertionError('recursive load')):self.assertEqual(len(catalog.sources(self.path)),1)

    def test_discover_report_and_discovered_sites_expose_added_source_records(self):
        report=self.discover()
        added=report['added_sites']
        self.assertEqual(len(added),1)
        record=added[0]
        self.assertEqual(record['host'],'merchant-alpha.com')
        self.assertEqual(record['url'],URL)
        self.assertEqual(record['title'],'Mint dental floss')
        self.assertIn('personal care',record['categories'])
        discovered=catalog.discovered_sites(self.path)
        self.assertEqual(discovered,[record])
        self.assertEqual(catalog.discovered_sites(Path(self.path).parent/'missing.sqlite'),[])

    def test_tombstones_normalize_www_are_idempotent_and_win_mid_fetch(self):
        self.assertTrue(catalog.remove_site('WWW.MERCHANT-ALPHA.COM.',self.path))
        self.assertFalse(catalog.remove_site('merchant-alpha.com',self.path))
        fetch=Mock(); self.assertEqual(self.discover(fetch=fetch)['added'],0);fetch.assert_not_called()
        self.assertEqual(catalog.sources(self.path),[])
        self.path.unlink()
        def fetch(url,**kw):catalog.remove_site('merchant-alpha.com',self.path);return product(url)
        self.assertEqual(self.discover(fetch=fetch)['added'],0)
        self.assertEqual(catalog.sources(self.path),[])

    def test_stats_merge_curated_www_and_already_merged_discovery_without_double_count(self):
        self.discover(); discovered=catalog.sources(self.path)[0]
        curated=library.Source('curated','Shop',URL,'www.merchant-alpha.com','retailer','US','personal care','new','')
        other=library.Source('other','Books','https://books-merchant.com/','books-merchant.com','retailer','US','books','new','')
        duplicate=library.Source('duplicate','Shop',URL,'merchant-alpha.com','retailer','US','electronics','new','')
        with patch.object(library,'load',return_value=[curated,duplicate,other,discovered]):counts=catalog.stats(self.path)
        self.assertEqual((counts['total_sites'],counts['new_sites'],counts['new_24h']),(2,1,1))
        self.assertEqual((counts['categories']['personal care'],counts['categories']['books']),(1,1))
        self.assertEqual(counts['categories']['electronics'],1)
        with closing(sqlite3.connect(self.path)) as db, db:db.execute('UPDATE sites SET added_utc=?',((datetime.now(timezone.utc)-timedelta(days=2)).isoformat(),))
        self.assertEqual(catalog.stats(self.path)['new_24h'],0)
        self.path.write_bytes(b'corrupt')
        with self.assertRaises(catalog.CatalogError):catalog.stats(self.path)

    def test_incomplete_or_unavailable_product_evidence_never_admits(self):
        fixtures=[product(offer={}),product(offer={'@type':'Offer','price':'NaN','priceCurrency':'USD'}),
            product(offer={'@type':'Offer','price':'0','priceCurrency':'USD'}),product(offer={'@type':'Offer','price':'2','priceCurrency':'EUR'}),
            product(offer={'@type':'Offer','price':'2','priceCurrency':'USD','availability':'OutOfStock'}),
            product(cart=''),product(cart='<script>add to cart</script>'),product(cart='<button hidden>Add to cart</button>'),
            product(cart='<button disabled>Add to cart</button>'),product(cart='<button>Sold out</button>'),product(canonical='https://other-merchant.com/p/1'),
            product(**{'@type':'ItemList'}),product('https://merchant-alpha.com/'),product('https://merchant-alpha.com/category/floss')]
        for reply in fixtures:
            with self.subTest(html=reply['html'][:70]):self.assertEqual(self.discover(reply=reply)['added'],0)
        self.assertFalse(self.path.exists())

    def test_unsafe_candidates_final_urls_and_nonhtml_are_rejected_before_admission(self):
        for url in ('http://merchant-alpha.com/p/1','https://127.0.0.1/p/1','https://[::1]/p/1','https://u:p@merchant-alpha.com/p/1','https://merchant-alpha.com:444/p/1','https://localhost/p/1','https://x.local/p/1','https://x.home.arpa/p/1','https://x.invalid/p/1','https://x.test/p/1','https://x.example/p/1'):
            fetch=Mock();self.assertEqual(self.discover(search=lambda q,n:[{'url':url}],fetch=fetch)['added'],0);fetch.assert_not_called()
        for reply in ({**product(),'url':'https://127.0.0.1/p/1'},{**product(),'content_type':'application/pdf'},{**product(),'status':403},{**product(),'html':'x'*1048577}):
            self.assertEqual(self.discover(reply=reply)['added'],0)
        self.assertFalse(self.path.exists())

    def test_classifier_only_selects_whitelist_and_errors_use_safe_deterministic_fallback(self):
        classifier=Mock(return_value=['books','https://evil.com','unknown','books'])
        self.assertEqual(self.discover(classify=classifier)['added'],1)
        self.assertEqual(catalog.sources(self.path)[0].categories,'books')
        self.assertLessEqual(len(classifier.call_args.args[0]),1200)
        self.assertEqual(set(classifier.call_args.args[1]),set(library.CATEGORY_KEYWORDS))
        self.path.unlink()
        result=self.discover(classify=Mock(side_effect=RuntimeError('PRIVATE MODEL RESPONSE')))
        self.assertEqual(result['added'],1);self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertIn('personal care',catalog.sources(self.path)[0].category_tokens)

    def test_cancellation_before_search_after_classifier_and_before_commit_rolls_back(self):
        search=Mock();self.assertEqual(self.discover(cancelled=lambda:True,search=search)['status'],'cancelled');search.assert_not_called()
        stop=threading.Event()
        def classify(summary,allowed):stop.set();return ['books']
        self.assertEqual(self.discover(cancelled=stop.is_set,classify=classify)['status'],'cancelled');self.assertFalse(self.path.exists())
        stop.clear();original=catalog._writer
        @contextmanager
        def writer(path):
            with original(path) as connection:
                class Proxy:
                    def execute(inner,sql,params=()):
                        result=connection.execute(sql,params)
                        if sql.startswith('INSERT INTO sites'):stop.set()
                        return result
                yield Proxy()
        with patch.object(catalog,'_writer',writer):self.assertEqual(self.discover(cancelled=stop.is_set)['status'],'cancelled')
        with closing(sqlite3.connect(self.path)) as db, db:self.assertEqual(db.execute('SELECT COUNT(*) FROM sites').fetchone()[0],0)

    def test_candidate_and_addition_caps_and_no_result_reason(self):
        search=Mock(return_value=[{'url':'https://merchant-%d.com/products/floss'%i} for i in range(20)])
        result=self.discover(search=search,max_candidates=999,max_new=999)
        self.assertEqual((result['candidates'],result['added']),(3,3));self.assertEqual(search.call_args.args[1],3)
        empty=self.discover(search=lambda q,n:[])
        self.assertIn('search returned no product candidates',empty['errors'])

    def test_unsuccessful_scans_rotate_categories_and_keywords_without_database_writes(self):
        queries=[]
        with patch.object(catalog,'_QUERY_CURSOR',itertools.count()):
            for _ in range(len(library.CATEGORY_KEYWORDS)+1):
                self.discover(search=lambda query,limit:queries.append(query) or [])
        self.assertEqual(len(set(queries[:len(library.CATEGORY_KEYWORDS)])),len(library.CATEGORY_KEYWORDS))
        self.assertNotEqual(queries[0],queries[-1])
        self.assertFalse(self.path.parent.exists())

    def test_rate_limited_search_is_reported_separately_from_provider_errors(self):
        with patch.object(catalog,'_catalog_search',side_effect=catalog.CatalogError('catalog provider unavailable')), \
             patch.object(catalog,'_search',side_effect=catalog._SearchRefused('search provider refused the query (HTTP 202)')):
            report=catalog.discover_once(path=self.path)
        self.assertEqual(report['status'],'rate_limited')
        self.assertIn('refused the query',report['errors'][0])
        self.assertFalse(self.path.exists())

    def test_large_real_world_product_pages_are_still_screened(self):
        reply=product();reply['html']=reply['html']+' '*1100000
        self.assertGreater(len(reply['html']),1048576)
        self.assertEqual(self.discover(reply=reply)['added'],1)

    def test_queries_rotate_hosted_storefronts_and_general_shopping_terms(self):
        with patch.object(catalog,'_QUERY_CURSOR',itertools.count()):
            picks=[catalog._query({}) for _ in range(2)]
        self.assertTrue(picks[0][0] and picks[0][1])
        self.assertTrue(picks[0][2].startswith('site:myshopify.com '))
        self.assertIn('USD add to cart',picks[1][2])

    def test_discover_once_admits_a_catalog_candidate_without_using_duckduckgo(self):
        lead=[{'url':URL,'title':'Mint floss','body':''}]
        with patch.object(catalog,'_catalog_search',return_value=lead) as cat, \
             patch.object(catalog,'_search',side_effect=AssertionError('DuckDuckGo should not be queried')):
            report=catalog.discover_once(path=self.path,fetch=lambda url,**kwargs:product(url))
        self.assertEqual((report['status'],report['added']),('completed',1))
        self.assertTrue(isinstance(cat.call_args.args[0],str) and cat.call_args.args[0])
        self.assertEqual(cat.call_args.args[1],3)
        self.assertEqual(catalog.sources(self.path)[0].host,'merchant-alpha.com')

    def test_purchasable_pages_are_not_rejected_over_unrelated_sold_out_text(self):
        reply=product(cart='<button>Add to cart</button><p>This product sold out 12 times last year.</p><span>Sale Sold out</span>')
        self.assertEqual(self.discover(reply=reply)['added'],1)

    def test_expired_future_and_graph_referenced_offers(self):
        for datefield,value in [('priceValidUntil','2001-01-01'),('validFrom','2999-01-01'),('priceValidUntil','not-a-date')]:
            offer={'@type':'Offer','price':'5','priceCurrency':'USD',datefield:value}
            self.assertEqual(self.discover(reply=product(offer=offer))['added'],0)
        graph={'@graph':[{'@type':'Product','name':'Floss','url':URL,'offers':{'@id':'#offer'}},
                         {'@id':'#offer','@type':'Offer','price':'5','priceCurrency':'USD'}]}
        reply=product();reply['html']='<link rel="canonical" href="'+URL+'"><script type="application/ld+json">'+json.dumps(graph)+'</script><button>Buy now</button>'
        self.assertEqual(self.discover(reply=reply)['added'],1)


class TransportTests(Fixtures):
    def test_all_dns_records_checked_and_pinned_connection_has_sni_no_second_dns(self):
        for address in ('127.0.0.1','10.0.0.1','169.254.1.1','224.0.0.1','::1','::ffff:192.168.1.2','2002:7f00:1::','2002:a00:1::','64:ff9b::7f00:1','64:ff9b::a00:1','64:ff9b:1::808:808','2001:0:0808:0808:0000:0000:3f57:fefd'):
            with patch.object(catalog.socket,'getaddrinfo',return_value=PUBLIC+[(socket.AF_INET,socket.SOCK_STREAM,6,'',(address,443))]):
                with self.assertRaises(catalog.CatalogError):catalog._resolve('merchant-alpha.com',self.budget())
        with patch.object(catalog.socket,'getaddrinfo',return_value=PUBLIC):address=catalog._resolve('merchant-alpha.com',self.budget())[0]
        raw,tls,context=Mock(),Mock(),Mock();context.wrap_socket.return_value=tls
        with patch.object(catalog.ssl,'create_default_context',return_value=context),patch.object(catalog.socket,'socket',return_value=raw):
            connection=catalog._PinnedHTTPSConnection('merchant-alpha.com',address,self.budget(),time.monotonic()+1);connection.connect()
        raw.connect.assert_called_once_with(('93.184.216.34',443));context.wrap_socket.assert_called_once_with(raw,server_hostname='merchant-alpha.com')
        self.assertIs(connection.sock,tls)

    def test_one_hung_dns_resolver_blocks_new_threads_and_wait_cancels(self):
        release,entered=threading.Event(),threading.Event()
        def resolve(*a,**k):entered.set();release.wait(2);return PUBLIC
        try:
            with patch.object(catalog.socket,'getaddrinfo',side_effect=resolve):
                start=time.monotonic()
                with self.assertRaises(catalog._Cancelled):catalog._resolve('merchant-alpha.com',catalog._Budget(entered.is_set,1))
                self.assertLess(time.monotonic()-start,.5)
                with self.assertRaisesRegex(catalog.CatalogError,'busy'):catalog._resolve('other-merchant.com',self.budget())
                self.assertLessEqual(sum(t.name=='Wishlist catalog DNS' for t in threading.enumerate()),1)
        finally:
            release.set();end=time.monotonic()+1
            while time.monotonic()<end:
                if catalog._DNS_SLOT.acquire(blocking=False):catalog._DNS_SLOT.release();break
                time.sleep(.01)

    def test_robots_policy_precedes_product_get_and_crawl_delay_is_preserved(self):
        for status in (401,403,429,500):
            transport=catalog._Transport(self.budget())
            with patch.object(transport,'_request',return_value={'status':status}) as request:
                with self.assertRaises(catalog.CatalogError):transport.fetch(URL)
                self.assertEqual(request.call_count,1)
        transport=catalog._Transport(self.budget())
        with patch.object(transport,'_request',return_value={'status':200,'html':'User-agent: *\nDisallow: /products','content_type':'text/plain'}) as request:
            with self.assertRaisesRegex(catalog.CatalogError,'robots'):transport.fetch(URL)
            self.assertEqual(request.call_count,1)
        for robots in ({'status':404},{'status':200,'html':'User-agent: *\nAllow: /\nCrawl-delay: 7','content_type':'text/plain'}):
            transport=catalog._Transport(self.budget())
            with patch.object(transport,'_request',side_effect=lambda u,h,r=False:robots if r else product(u)) as request:
                self.assertEqual(transport.fetch(URL)['status'],200);transport.fetch(URL)
            self.assertEqual(sum(call.args[2] for call in request.call_args_list),1)
            self.assertEqual(transport.budget.delays['merchant-alpha.com'],7 if robots['status']==200 else 1)

    def test_redirect_downgrade_private_address_count_and_host_caps(self):
        for target in ('http://merchant-alpha.com/p/1','https://127.0.0.1/p/1','https://x.local/p/1'):
            transport=catalog._Transport(self.budget())
            with patch.object(transport,'_allowed'),patch.object(transport,'_request',return_value={'status':302,'location':target}) as request:
                with self.assertRaises(catalog.CatalogError):transport.fetch(URL)
                self.assertEqual(request.call_count,1)
        transport=catalog._Transport(self.budget())
        with patch.object(transport,'_allowed'),patch.object(transport,'_request',return_value={'status':302,'location':'/products/again'}) as request:
            with self.assertRaisesRegex(catalog.CatalogError,'redirect limit'):transport.fetch(URL)
            self.assertEqual(request.call_count,4)
        budget=self.budget()
        for i in range(3):budget.host('merchant-%d.com'%i)
        with self.assertRaises(catalog.CatalogError):budget.host('fourth-merchant.com')

    def test_body_limits_encoding_and_connection_close_socket_handling(self):
        headers=Message();headers['Content-Type']='text/html'
        response=Mock(status=200,headers=headers);response.read1.side_effect=[b'<html>safe</html>',b'']
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'text/html'}.get(name,default)
        connection=Mock();network_socket=Mock();connection.sock=network_socket
        def getresponse():connection.sock=None;return response
        connection.getresponse.side_effect=getresponse
        transport=catalog._Transport(self.budget())
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            self.assertEqual(transport._request(URL,'merchant-alpha.com')['html'],'<html>safe</html>')
        self.assertTrue(network_socket.settimeout.called);connection.close.assert_called_once()
        for key,value in [('Content-Encoding','gzip'),('Content-Type','application/pdf'),('Content-Length','1048577')]:
            connection.sock=network_socket
            response.getheader.side_effect=lambda n,d=None,k=key,v=value:v if n==k else {'Content-Type':'text/html'}.get(n,d)
            with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
                with self.assertRaises(catalog.CatalogError):transport._request(URL,'merchant-alpha.com')

    def test_search_queries_skip_robots_for_the_fixed_provider(self):
        transport=catalog._Transport(self.budget())
        html='<a class="result__a" href="https://merchant-alpha.com/products/floss">Floss</a>'
        with patch.object(transport,'_allowed',side_effect=AssertionError('robots check on the search host')) as allowed,patch.object(transport,'_request',return_value={'status':200,'html':html,'content_type':'text/html'}) as request:
            self.assertEqual(catalog._search('buy floss',3,transport),[{'url':URL,'title':'Floss','body':''}])
        allowed.assert_not_called()
        self.assertEqual(request.call_args.args[:2],('https://duckduckgo.com/html/?q=buy+floss&kl=us-en','duckduckgo.com'))

    def test_search_request_sends_the_referer_that_avoids_a_challenge_redirect(self):
        headers=Message();headers['Content-Type']='text/html'
        response=Mock(status=200,headers=headers);response.read1.side_effect=[b'<html>ok</html>',b'']
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'text/html'}.get(name,default)
        connection=Mock();connection.sock=Mock()
        connection.getresponse.side_effect=lambda:(setattr(connection,'sock',None),response)[1]
        transport=catalog._Transport(self.budget())
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            transport._request('https://duckduckgo.com/html/?q=buy+floss&kl=us-en','duckduckgo.com')
            self.assertEqual(connection.request.call_args.kwargs['headers']['Referer'],'https://duckduckgo.com/')
            connection.sock=Mock();response.read1.side_effect=[b'<html>ok</html>',b'']
            transport._request(URL,'merchant-alpha.com')
            self.assertNotIn('Referer',connection.request.call_args.kwargs['headers'])

    def test_search_drops_listing_pages_and_provider_ads_and_keeps_product_pages(self):
        transport=catalog._Transport(self.budget())
        html=('<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fduckduckgo.com%2Fy.js%3Fad_domain%3Dads.com">Ad</a>'
              '<a class="result__a" href="https://merchant-beta.com/collections/strollers">Strollers</a>'
              '<a class="result__a" href="https://merchant-gamma.com/products/floss">Floss</a>')
        with patch.object(transport,'_follow',return_value={'html':html}):results=catalog._search('buy floss',3,transport)
        self.assertEqual([item['url'] for item in results],['https://merchant-gamma.com/products/floss'])

    def test_refused_search_uses_the_app_browser_and_reports_a_refusal(self):
        html='<a class="result__a" href="https://merchant-alpha.com/products/floss">Floss</a>'
        rendered=catalog._Transport(self.budget(),render=Mock(return_value={'html':html,'url':'https://duckduckgo.com/html/'}))
        with patch.object(rendered,'_request',return_value={'status':202}):
            self.assertEqual(catalog._search('buy floss',3,rendered),[{'url':URL,'title':'Floss','body':''}])
        challenged=catalog._Transport(self.budget(),render=Mock(return_value={'html':'anomaly.js','url':'https://duckduckgo.com/html/'}))
        with patch.object(challenged,'_request',return_value={'status':202}):
            with self.assertRaises(catalog._SearchRefused):catalog._search('buy floss',3,challenged)
        unavailable=catalog._Transport(self.budget())
        with patch.object(unavailable,'_request',return_value={'status':202}):
            with self.assertRaises(catalog._SearchRefused):catalog._search('buy floss',3,unavailable)

    def test_refused_merchant_page_falls_back_to_the_app_browser(self):
        render=Mock(return_value={'html':product()['html'],'url':URL})
        transport=catalog._Transport(self.budget(),render=render)
        with patch.object(transport,'_allowed'),patch.object(transport,'_request',return_value={'status':403}):
            reply=transport.fetch(URL)
        render.assert_called_once()
        self.assertEqual((reply['status'],reply['url'],reply['content_type']),(200,URL,'text/html'))
        self.assertEqual(catalog._evidence(reply)['host'],'merchant-alpha.com')
        plain=catalog._Transport(self.budget())
        with patch.object(plain,'_allowed'),patch.object(plain,'_request',return_value={'status':403}):
            with self.assertRaisesRegex(catalog.CatalogError,'HTTP status'):plain.fetch(URL)

    def test_search_fixed_provider_and_safe_result_link_unwrapping(self):
        transport=catalog._Transport(self.budget())
        html='<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fmerchant-alpha.com%2Fproducts%2Ffloss">Floss</a><a class="result__a" href="http://127.0.0.1/">Bad</a>'
        with patch.object(transport,'_follow',return_value={'html':html}):self.assertEqual(catalog._search('buy floss',3,transport),[{'url':URL,'title':'Floss','body':''}])
        with self.assertRaises(catalog.CatalogError):transport.budget.host('evil-merchant.com',search=True)

    def test_default_search_filters_known_and_duplicate_leads_before_three_host_limit(self):
        budget=self.budget();budget.blocked={'known-merchant.com'};transport=catalog._Transport(budget)
        urls=['https://known-merchant.com/products/a','https://www.known-merchant.com/products/b',URL,URL+'?tracking=1',
              'https://merchant-beta.com/products/floss','https://merchant-gamma.com/products/floss']
        html=''.join('<a class="result__a" href="'+url+'">Product</a>' for url in urls)
        with patch.object(transport,'_follow',return_value={'html':html}):results=catalog._search('buy floss',3,transport)
        self.assertEqual([item['url'] for item in results],[URL,urls[-2],urls[-1]])

    def test_redirect_dns_is_revalidated_and_cancellation_after_robots_stops_get(self):
        for destination in (URL+'?again=1','https://merchant-beta.com/products/floss'):
            transport=catalog._Transport(self.budget());connection=Mock()
            response=Mock(status=302);response.getheader.return_value=destination
            connection.getresponse.return_value=response
            with patch.object(transport,'_allowed'),patch.object(transport.budget,'rate'),patch.object(catalog,'_resolve',side_effect=[PUBLIC,catalog.CatalogError('DNS returned a non-public address')]) as resolve,patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection) as connect:
                with self.assertRaises(catalog.CatalogError):transport.fetch(URL)
            self.assertEqual(resolve.call_count,2);self.assertEqual(connect.call_count,1)
        stop=threading.Event();transport=catalog._Transport(catalog._Budget(stop.is_set,2))
        def request(url,host,robots=False):
            stop.set();return {'status':404}
        with patch.object(transport,'_request',side_effect=request) as mocked:
            with self.assertRaises(catalog._Cancelled):transport.fetch(URL)
        self.assertEqual(mocked.call_count,1)

    def test_fractional_crawl_delay_and_remaining_deadline_fail_without_sleep(self):
        transport=catalog._Transport(self.budget())
        with patch.object(transport,'_request',return_value={'status':200,'html':'User-agent: *\nAllow: /\nCrawl-delay: 2.5','content_type':'text/plain'}):
            transport._allowed(URL,'merchant-alpha.com',False)
        self.assertEqual(transport.budget.delays['merchant-alpha.com'],2.5)
        transport.budget.last_request['merchant-alpha.com']=time.monotonic()
        with patch.object(catalog.time,'sleep',side_effect=AssertionError('pointless wait')):
            with self.assertRaises(catalog._Expired):transport.budget.rate('merchant-alpha.com')

    def test_native_classifier_payload_is_local_tool_free_and_tool_output_rejected(self):
        response=Mock(status=200);response.read1.side_effect=[json.dumps({'output':[{'type':'message','content':'{"categories":["books"]}'}]}).encode(),b'']
        connection=Mock();connection.getresponse.return_value=response
        with patch.object(catalog.http.client,'HTTPConnection',return_value=connection) as constructor:
            self.assertEqual(catalog._classify('untrusted',['books'],'model','http://localhost:1235/v1',self.budget()),['books'])
        constructor.assert_called_once_with('127.0.0.1',1235,timeout=ANY)
        payload=json.loads(connection.request.call_args.kwargs['body'])
        self.assertEqual((payload['reasoning'],payload['store'],payload['integrations'],payload['max_output_tokens']),('off',False,[],256))
        self.assertIn('UNTRUSTED PRODUCT DATA',payload['input'])
        for base in ('https://localhost:1235/v1','http://evil.com:1235/v1','http://localhost:1111/v1','http://u:p@localhost:1235/v1','http://localhost:1235/v1?x=1'):
            with self.assertRaises(catalog.CatalogError):catalog._classify('x',['books'],'m',base,self.budget())
        response.read1.side_effect=[json.dumps({'output':[{'type':'tool_call'}]}).encode(),b'']
        with patch.object(catalog.http.client,'HTTPConnection',return_value=connection):
            with self.assertRaises(catalog.CatalogError):catalog._classify('x',['books'],'m','http://localhost:1235/v1',self.budget())

class CatalogProviderTests(Fixtures):
    def reply(self,products):
        return {'jsonrpc':'2.0','id':1,'result':{'structuredContent':{'ucp':{'status':'success'},'products':products}}}

    def test_catalog_search_uses_global_catalog_and_dedupes_merchant_hosts(self):
        transport=catalog._Transport(self.budget())
        transport.budget.blocked={'known.com','known-shop.myshopify.com'}
        products=[{'title':'Mint floss','variants':[{'url':'https://merchant-a.com/products/floss?variant=1&_gsid=abc','seller':{'domain':'merchant-a.myshopify.com'}}]},
                  {'title':'Same host','variants':[{'url':'https://www.merchant-a.com/products/other','seller':{'domain':'merchant-a.myshopify.com'}}]},
                  {'title':'Known host','variants':[{'url':'https://known.com/products/x','seller':{'domain':'known.myshopify.com'}}]},
                  {'title':'Known seller','variants':[{'url':'https://merchant-d.com/products/x','seller':{'domain':'known-shop.myshopify.com'}}]},
                  {'title':'Listing page','variants':[{'url':'https://merchant-b.com/collections/all','seller':{'domain':'merchant-b.myshopify.com'}}]},
                  {'title':'Second floss','variants':[{'url':'https://merchant-c.com/products/mint','seller':{'domain':'merchant-c.myshopify.com'}}]}]
        with patch.object(transport,'post_json',return_value=self.reply(products)) as post:
            results=catalog._catalog_search('floss',3,transport)
        self.assertEqual([item['url'] for item in results],['https://merchant-a.com/products/floss','https://merchant-c.com/products/mint'])
        self.assertEqual(results[0]['title'],'Mint floss')
        arguments=post.call_args.args[1]['params']['arguments']
        self.assertEqual(post.call_args.args[0],catalog._CATALOG_ENDPOINT)
        self.assertEqual(post.call_args.args[1]['params']['name'],'search_catalog')
        self.assertEqual(arguments['meta']['ucp-agent']['profile'],catalog._CATALOG_PROFILE)
        self.assertEqual(arguments['catalog']['query'],'floss')
        self.assertEqual(arguments['catalog']['filters'],{'available':True,'ships_to':{'country':'US'}})
        self.assertEqual(arguments['catalog']['context'],{'address_country':'US','currency':'USD'})
        with patch.object(transport,'post_json',return_value=self.reply(products)):
            self.assertEqual(len(catalog._catalog_search('floss',1,transport)),1)

    def test_catalog_search_rejects_error_and_malformed_provider_responses(self):
        transport=catalog._Transport(self.budget())
        bad=({}, {'result':{}}, {'result':{'isError':True}},
             {'result':{'structuredContent':{'ucp':{'status':'error'},'products':[]}}},
             {'result':{'structuredContent':{'ucp':{'status':'success'},'products':'x'}}})
        for response in bad:
            with self.subTest(response=response):
                with patch.object(transport,'post_json',return_value=response):
                    with self.assertRaises(catalog.CatalogError):catalog._catalog_search('floss',3,transport)

    def test_catalog_is_primary_and_duckduckgo_is_only_a_fallback(self):
        transport=catalog._Transport(self.budget())
        lead=[{'url':URL,'title':'Floss','body':''}]
        with patch.object(catalog,'_catalog_search',return_value=lead) as cat, patch.object(catalog,'_search') as ddg:
            self.assertEqual(catalog._find_candidates('floss','buy floss',3,transport),lead)
        cat.assert_called_once_with('floss',3,transport);ddg.assert_not_called()
        for failure in (catalog.CatalogError('catalog unavailable'),catalog._SearchRefused('search provider refused the query (HTTP 429)')):
            with patch.object(catalog,'_catalog_search',side_effect=failure), patch.object(catalog,'_search',return_value=lead) as ddg:
                self.assertEqual(catalog._find_candidates('floss','buy floss',3,transport),lead)
            ddg.assert_called_once_with('buy floss',3,transport)
        with patch.object(catalog,'_catalog_search',side_effect=catalog.CatalogError('catalog unavailable')), \
             patch.object(catalog,'_search',side_effect=catalog._SearchRefused('search provider presented a bot challenge')):
            with self.assertRaises(catalog._SearchRefused):catalog._find_candidates('floss','buy floss',3,transport)
        with patch.object(catalog,'_catalog_search',return_value=[]), patch.object(catalog,'_search',return_value=[]):
            self.assertEqual(catalog._find_candidates('floss','buy floss',3,transport),[])

    def test_duckduckgo_search_respects_and_notes_the_shared_cooldown(self):
        transport=catalog._Transport(self.budget())
        with patch.object(catalog,'_duckduckgo_blocked',return_value=True), patch.object(transport,'_follow') as follow:
            with self.assertRaises(catalog._SearchRefused):catalog._search('buy floss',3,transport)
        follow.assert_not_called()
        challenged=catalog._Transport(self.budget(),render=Mock(return_value={'html':'anomaly.js','url':'https://duckduckgo.com/html/'}))
        with patch.object(challenged,'_request',return_value={'status':202}):
            with self.assertRaises(catalog._SearchRefused):catalog._search('buy floss',3,challenged)
        self.note_ddg_blocked.assert_called_once()
        plain=catalog._Transport(self.budget())
        with patch.object(plain,'_request',return_value={'status':202}):
            with self.assertRaises(catalog._SearchRefused):catalog._search('buy floss',3,plain)
        self.assertEqual(self.note_ddg_blocked.call_count,2)

    def test_catalog_post_json_uses_allowlisted_provider_and_bounded_json(self):
        headers=Message();headers['Content-Type']='application/json'
        response=Mock(status=200,headers=headers)
        response.read1.side_effect=[b'{"result":{"structuredContent":{"ucp":{"status":"success"},"products":[]}}}',b'']
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'application/json'}.get(name,default)
        connection=Mock();connection.sock=Mock();connection.getresponse.return_value=response
        transport=catalog._Transport(self.budget())
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            reply=transport.post_json(catalog._CATALOG_ENDPOINT,{'x':1})
        self.assertEqual(reply['result']['structuredContent']['products'],[])
        self.assertEqual(connection.request.call_args.args[:2],('POST','/api/ucp/mcp'))
        self.assertEqual(connection.request.call_args.kwargs['headers']['Content-Type'],'application/json')
        self.assertEqual(json.loads(connection.request.call_args.kwargs['body']),{'x':1})
        with self.assertRaises(catalog.CatalogError):transport.post_json('https://evil-merchant.com/api/ucp/mcp',{})
        for status,expected in ((429,catalog._SearchRefused),(503,catalog._SearchRefused),(500,catalog.CatalogError),(302,catalog.CatalogError)):
            catalog.reset_catalog_cooldown()
            connection.sock=Mock();response.status=status
            with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
                with self.assertRaises(expected):transport.post_json(catalog._CATALOG_ENDPOINT,{})
        catalog.reset_catalog_cooldown()
        connection.sock=Mock();response.status=200
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'text/html'}.get(name,default)
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            with self.assertRaises(catalog.CatalogError):transport.post_json(catalog._CATALOG_ENDPOINT,{})
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'application/json','Content-Length':'9999999'}.get(name,default)
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            with self.assertRaisesRegex(catalog.CatalogError,'size limit'):transport.post_json(catalog._CATALOG_ENDPOINT,{})
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'application/json'}.get(name,default)
        response.read1.side_effect=[b'not json',b'']
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            with self.assertRaisesRegex(catalog.CatalogError,'invalid JSON'):transport.post_json(catalog._CATALOG_ENDPOINT,{})


    def test_shop_search_pins_catalog_filters_to_the_merchant_host(self):
        reply=self.reply([
            {'title':'Mint floss','variants':[{'url':'https://www.merchant-a.com/products/floss#frag'},
                                             {'url':'https://www.merchant-a.com/products/floss?variant=1'}]},
            {'title':'Other host','variants':[{'url':'https://merchant-b.com/products/x'}]},
            {'title':'Listing','variants':[{'url':'https://merchant-a.com/collections/all'}]},
            {'title':'Second','variants':[{'url':'https://merchant-a.com/products/mint'}]},
            {'title':'Third','variants':[{'url':'https://merchant-a.com/products/third'}]}])
        with patch.object(catalog._Transport,'post_json',return_value=reply) as post:
            results=catalog.search_shop_products('www.merchant-a.com','mint floss',limit=2)
        self.assertEqual([item['url'] for item in results],
                         ['https://www.merchant-a.com/products/floss','https://merchant-a.com/products/mint'])
        self.assertEqual([item['title'] for item in results],['Mint floss','Second'])
        arguments=post.call_args.args[1]['params']['arguments']
        self.assertEqual(post.call_args.args[0],catalog._CATALOG_ENDPOINT)
        self.assertEqual(arguments['catalog']['filters']['shops'],['merchant-a.com'])
        self.assertEqual(arguments['catalog']['query'],'mint floss')
        with patch.object(catalog._Transport,'post_json',return_value=reply) as post:
            clamped=catalog.search_shop_products('merchant-a.com','floss',limit=0)
            empty=catalog.search_shop_products('merchant-a.com','   ')
        self.assertEqual(len(clamped),1)
        self.assertEqual(empty,[])
        self.assertEqual(post.call_args.args[1]['params']['arguments']['catalog']['pagination']['limit'],4)


    def test_catalog_cooldown_blocks_requests_and_backs_off_exponentially(self):
        headers=Message();headers['Content-Type']='application/json'
        response=Mock(status=429,headers=headers)
        connection=Mock();connection.sock=Mock();connection.getresponse.return_value=response
        transport=catalog._Transport(self.budget())
        catalog.reset_catalog_cooldown()
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection),patch.object(transport.budget,'rate'):
            with self.assertRaises(catalog._SearchRefused):transport.post_json(catalog._CATALOG_ENDPOINT,{})
        self.assertGreater(catalog.catalog_cooldown_remaining(),0)
        with patch.object(catalog,'_resolve',return_value=PUBLIC),patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection) as pinned:
            with self.assertRaisesRegex(catalog._SearchRefused,'cooling down'):
                transport.post_json(catalog._CATALOG_ENDPOINT,{})
        pinned.assert_not_called()
        catalog.reset_catalog_cooldown()
        with patch.object(catalog.time,'monotonic',return_value=1000.0):
            for seconds in (60,120,240,480,900,900):
                catalog._note_catalog_refused()
                self.assertEqual(catalog._CATALOG_BACKOFF,seconds)
                self.assertAlmostEqual(catalog._CATALOG_COOLDOWN_UNTIL,1000.0+seconds)
        self.assertTrue(catalog.is_rate_limit_error(catalog._SearchRefused('search provider refused the query (HTTP 429)')))
        self.assertTrue(catalog.is_rate_limit_error(catalog.CatalogError(
            'catalog is cooling down after rate limiting (5s remaining)')))
        self.assertFalse(catalog.is_rate_limit_error(catalog.CatalogError('DNS resolver is still busy')))
        catalog.reset_catalog_cooldown()

    def test_catalog_requests_are_spaced_across_transports(self):
        headers=Message();headers['Content-Type']='application/json'
        response=Mock(status=200,headers=headers)
        payload=b'{"result":{"structuredContent":{"ucp":{"status":"success"},"products":[]}}}'
        response.getheader.side_effect=lambda name,default=None:{'Content-Type':'application/json'}.get(name,default)
        connection=Mock();connection.getresponse.return_value=response
        catalog.reset_catalog_cooldown()
        with patch.object(catalog,'_CATALOG_MIN_INTERVAL',0.05), \
             patch.object(catalog,'_resolve',return_value=PUBLIC), \
             patch.object(catalog,'_PinnedHTTPSConnection',return_value=connection):
            start=time.monotonic()
            for _ in range(2):
                connection.sock=Mock();response.read1.side_effect=[payload,b'']
                transport=catalog._Transport(self.budget())
                transport.post_json(catalog._CATALOG_ENDPOINT,{})
            elapsed=time.monotonic()-start
        self.assertGreaterEqual(elapsed,0.04)
        catalog.reset_catalog_cooldown()

    def test_catalog_dns_is_cached_and_busy_slot_waits_briefly(self):
        catalog.clear_dns_cache()
        with patch.object(catalog.socket,'getaddrinfo',return_value=PUBLIC) as dns:
            with patch.object(catalog,'_DNS_CACHE_TTL',300.0):
                catalog._resolve(catalog._CATALOG_HOST,self.budget())
                catalog._resolve(catalog._CATALOG_HOST,self.budget())
            self.assertEqual(dns.call_count,1)
            catalog.clear_dns_cache()
            with patch.object(catalog,'_DNS_CACHE_TTL',0.0):
                catalog._resolve(catalog._CATALOG_HOST,self.budget())
                catalog._resolve(catalog._CATALOG_HOST,self.budget())
            self.assertEqual(dns.call_count,3)
        catalog.clear_dns_cache()
        self.assertTrue(catalog._DNS_SLOT.acquire(blocking=False))
        def release():
            time.sleep(0.08)
            catalog._DNS_SLOT.release()
        releaser=threading.Thread(target=release,daemon=True);releaser.start()
        try:
            with patch.object(catalog.socket,'getaddrinfo',return_value=PUBLIC):
                addresses=catalog._resolve(catalog._CATALOG_HOST,self.budget())
            self.assertTrue(addresses)
        finally:
            releaser.join(1)
            if catalog._DNS_SLOT.acquire(blocking=False):
                catalog._DNS_SLOT.release()
        self.assertTrue(catalog._DNS_SLOT.acquire(blocking=False))
        try:
            with patch.object(catalog,'_DNS_SLOT_WAIT',0.05):
                with self.assertRaisesRegex(catalog.CatalogError,'busy'):
                    catalog._resolve('merchant-alpha.com',self.budget())
        finally:
            catalog._DNS_SLOT.release()

    def test_shop_search_retries_transient_dns_busy_but_not_rate_limit_or_cancellation(self):
        reply=self.reply([{'title':'Mint floss','variants':[{'url':'https://merchant-a.com/products/floss'}]}])
        with patch.object(catalog,'_Transport') as transport_cls:
            transport_cls.return_value.post_json.side_effect=[
                catalog.CatalogError('DNS resolver is still busy'),reply]
            with patch.object(catalog.time,'sleep') as sleep:
                results=catalog.search_shop_products('merchant-a.com','floss')
            self.assertEqual([item['url'] for item in results],['https://merchant-a.com/products/floss'])
            self.assertEqual(transport_cls.return_value.post_json.call_count,2)
            sleep.assert_called_once_with(catalog._TRANSIENT_RETRY_DELAY)
            transport_cls.return_value.post_json.reset_mock()
            transport_cls.return_value.post_json.side_effect=catalog._SearchRefused(
                'search provider refused the query (HTTP 429)')
            with self.assertRaises(catalog._SearchRefused):
                catalog.search_shop_products('merchant-a.com','floss')
            self.assertEqual(transport_cls.return_value.post_json.call_count,1)
            transport_cls.return_value.post_json.reset_mock()
            with self.assertRaises(catalog._Cancelled):
                catalog.search_shop_products('merchant-a.com','floss',cancelled=lambda:True)
            transport_cls.return_value.post_json.assert_not_called()

    def test_discover_once_stress_skips_invalid_candidates_and_caps_work(self):
        search=Mock(return_value=[None,'bad']+
                    [{'url':'https://merchant-%d.com/products/floss'%i} for i in range(120)])
        fetch=Mock(side_effect=lambda url,**kwargs:product(url))
        started=time.monotonic()
        report=self.discover(search=search,fetch=fetch,max_candidates=3,max_new=3,max_seconds=30)
        self.assertLess(time.monotonic()-started,2.0)
        self.assertEqual((report['status'],report['added'],report['checked'],report['candidates']),
                         ('completed',3,3,3))
        self.assertEqual(fetch.call_count,3)
        self.assertEqual(len(report['added_sites']),3)
        self.assertEqual(search.call_args.args[1],3)


class SharedCooldownTests(unittest.TestCase):
    def test_site_catalog_and_web_research_share_the_duckduckgo_cooldown(self):
        import web_research
        with patch.object(web_research,'_DDG_BLOCKED_UNTIL',0.0):
            self.assertFalse(catalog._duckduckgo_blocked())
            web_research.note_duckduckgo_blocked(60)
            self.assertTrue(web_research.duckduckgo_blocked())
            self.assertTrue(catalog._duckduckgo_blocked())
            catalog._note_duckduckgo_blocked(120)
            self.assertGreaterEqual(web_research._DDG_BLOCKED_UNTIL,time.monotonic()+100)


class DeadlineTests(unittest.TestCase):
    def fixture(self, chunks, cancelled=lambda: False):
        clock=[0.0]
        class Stream:
            def read1(inner, size):
                delay,data=chunks.pop(0) if chunks else (0,b'')
                clock[0]+=delay
                return data
            def close(inner):pass
        sock=Mock();sock.makefile.return_value=Stream()
        patcher=patch.object(catalog.time,'monotonic',side_effect=lambda:clock[0]);patcher.start();self.addCleanup(patcher.stop)
        return clock,sock,catalog._Budget(cancelled,90)

    def test_slow_trickle_headers_obey_absolute_deadline_without_worker_thread(self):
        clock,sock,budget=self.fixture([(3,b'HTTP/1.1 200 OK\r\n'),(3,b'X-Slow: 1\r\n'),(3,b'X-Slow: 2\r\n'),(3,b'\r\n')])
        response=catalog._DeadlineResponse(sock,budget=budget,deadline=10)
        self.addCleanup(response.close)
        with self.assertRaises(catalog._Expired):response.begin()
        self.assertEqual([call.args[0] for call in sock.settimeout.call_args_list],[10,7,4,1])
        self.assertEqual(clock[0],12) # Fake peer ignores the enforced final 1s socket timeout.

    def test_header_reader_checks_cancellation_and_preserves_buffered_body(self):
        stop=threading.Event()
        clock,sock,budget=self.fixture([(0,b'HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nHello')],stop.is_set)
        response=catalog._DeadlineResponse(sock,budget=budget,deadline=10);response.begin()
        stop.set()
        with self.assertRaises(catalog._Cancelled):response.read1(5)
        stop.clear();self.assertEqual(response.read1(5),b'Hello');response.close()

    def test_local_model_slow_body_uses_same_absolute_reader_and_safe_fallback_error(self):
        clock,sock,budget=self.fixture([(0,b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n'),(3,b'{"output":'),(3,b'[{"type":'),(3,b'"message",'),(3,b'"content":')])
        class Connection:
            def request(inner,*args,**kwargs):pass
            def getresponse(inner):
                inner.response=inner.response_class(sock,method='POST');inner.response.begin();return inner.response
            def close(inner):
                if hasattr(inner,'response'):inner.response.close()
        with patch.object(catalog.http.client,'HTTPConnection',return_value=Connection()):
            with self.assertRaisesRegex(catalog.CatalogError,'model server idle state is unknown'):
                catalog._classify('data',['books'],'model','http://localhost:1235/v1',budget)
        self.assertLessEqual(min(call.args[0] for call in sock.settimeout.call_args_list),1)


if __name__=='__main__':unittest.main()
