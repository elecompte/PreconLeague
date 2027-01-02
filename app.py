import os, sqlite3, json, secrets, hmac, hashlib, time, re, threading, tempfile, zipfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, urlencode, parse_qs, quote
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from pathlib import Path
import struct
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
DB=os.getenv('DB_PATH','/data/league.db'); PASSWORD=os.getenv('ADMIN_PASSWORD',''); PORT=int(os.getenv('PORT','8080'))
if not PASSWORD: raise SystemExit('Set ADMIN_PASSWORD before starting')
Path(DB).parent.mkdir(parents=True,exist_ok=True)
def connect():
 c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); return c
LEGACY_STOCK_RULE='Week 1: no upgrades.\nStarting week 2, upgrades are allowed within the weekly limits.'
UPGRADE_RULE='Upgrades are allowed from Week 1 within the weekly limits.'
DEFAULT={'name':'Commander Precon League','weeks':8,'budget':10,'cardLimit':5,'rollover':True,'week1Rollover':False,'rules':'Start with an unmodified Commander precon.\n'+UPGRADE_RULE+'\nFollow normal Commander legality.\nNo new Game Changers or intentional two-card infinite combos.','scoring':[{'id':'play','name':'Participation','points':2},{'id':'win','name':'Win','points':3},{'id':'sport','name':'Sportsmanship','points':2}]}
with closing(connect()) as c, c:
 c.executescript('CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL); CREATE TABLE IF NOT EXISTS players(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, deck TEXT NOT NULL, link TEXT NOT NULL DEFAULT ""); CREATE TABLE IF NOT EXISTS games(id INTEGER PRIMARY KEY, week INTEGER NOT NULL, date TEXT NOT NULL, notes TEXT NOT NULL, results TEXT NOT NULL); CREATE TABLE IF NOT EXISTS upgrades(id INTEGER PRIMARY KEY, player INTEGER REFERENCES players(id), week INTEGER NOT NULL, added TEXT NOT NULL, removed TEXT NOT NULL, cost INTEGER NOT NULL); CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY);')
 columns={r['name'] for r in c.execute('PRAGMA table_info(players)')}
 for column in ('commander','art','card_url','artist'):
  if column not in columns: c.execute("ALTER TABLE players ADD COLUMN "+column+" TEXT NOT NULL DEFAULT ''")
 if 'active' not in columns: c.execute('ALTER TABLE players ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
 c.executescript('CREATE TABLE IF NOT EXISTS accounts(player_id INTEGER PRIMARY KEY REFERENCES players(id), username TEXT NOT NULL UNIQUE COLLATE NOCASE, salt TEXT NOT NULL, password_hash TEXT NOT NULL); CREATE TABLE IF NOT EXISTS login_sessions(token TEXT PRIMARY KEY, player_id INTEGER REFERENCES players(id), expires INTEGER NOT NULL); DELETE FROM login_sessions WHERE expires < '+str(int(time.time()))+'; DELETE FROM sessions;')
 c.execute('INSERT OR IGNORE INTO settings VALUES(1,?)',(json.dumps(DEFAULT),))
 saved=json.loads(c.execute('SELECT data FROM settings WHERE id=1').fetchone()[0])
 if LEGACY_STOCK_RULE in saved.get('rules',''):
  saved['rules']=saved['rules'].replace(LEGACY_STOCK_RULE,UPGRADE_RULE)
  c.execute('UPDATE settings SET data=? WHERE id=1',(json.dumps(saved),))
with closing(connect()) as c, c:
 c.execute("CREATE TABLE IF NOT EXISTS game_imports(source_key TEXT PRIMARY KEY, game_id INTEGER NOT NULL UNIQUE REFERENCES games(id) ON DELETE CASCADE, metadata TEXT NOT NULL)")
with closing(connect()) as c, c:
 c.executescript("CREATE TABLE IF NOT EXISTS discord_profiles(player_id INTEGER PRIMARY KEY REFERENCES players(id), discord_id TEXT UNIQUE NOT NULL, username TEXT NOT NULL, global_name TEXT NOT NULL, avatar TEXT NOT NULL); CREATE TABLE IF NOT EXISTS player_aliases(player_id INTEGER PRIMARY KEY REFERENCES players(id), names TEXT NOT NULL); CREATE TABLE IF NOT EXISTS discord_states(state_hash TEXT PRIMARY KEY, player_id INTEGER NOT NULL REFERENCES players(id), session_hash TEXT NOT NULL, expires INTEGER NOT NULL)")
DISCORD_DIR=Path(DB).parent/'discord-avatars'
DISCORD_DIR.mkdir(exist_ok=True)
def discord_config():
 cid=os.getenv('DISCORD_CLIENT_ID',''); secret=os.getenv('DISCORD_CLIENT_SECRET',''); redirect=os.getenv('DISCORD_REDIRECT_URI','')
 return (cid,secret,redirect) if cid and secret and redirect.startswith('https://') else None
def discord_digest(value): return hashlib.sha256(value.encode()).hexdigest()
def aliases_for(c,pid):
 row=c.execute('SELECT names FROM player_aliases WHERE player_id=?',(pid,)).fetchone()
 profile=c.execute('SELECT username,global_name FROM discord_profiles WHERE player_id=?',(pid,)).fetchone()
 return list(dict.fromkeys([*(json.loads(row[0]) if row else []),*([x for x in profile if x] if profile else [])]))
def attach_discord(c,players,admin=False,me=None,integration=False):
 for p in players:
  row=c.execute('SELECT username,global_name,avatar FROM discord_profiles WHERE player_id=?',(p['id'],)).fetchone()
  p['avatar']=row['avatar'] if row else ''
  if integration: p['aliases']=aliases_for(c,p['id'])
  elif admin or me==p['id']:
   p['discord']={'username':row['username'],'global_name':row['global_name']} if row else None
   manual=c.execute('SELECT names FROM player_aliases WHERE player_id=?',(p['id'],)).fetchone()
   p['aliases']=json.loads(manual[0]) if manual else []
   p['match_names']=aliases_for(c,p['id'])
 return players
BRAND_DIR=Path(DB).parent/'branding'
BRAND_DIR.mkdir(exist_ok=True)
BRAND_FILES={'logo':'logo.png','icon':'icon.png'}
def branding():
 return {kind:('/branding/'+filename+'?v='+str((BRAND_DIR/filename).stat().st_mtime_ns)) if (BRAND_DIR/filename).is_file() else '' for kind,filename in BRAND_FILES.items()}
def settings(c): return json.loads(c.execute('SELECT data FROM settings').fetchone()[0])
def state(c):
 d={'settings':settings(c),'branding':branding()}
 for table in ['players','games','upgrades']: d[table]=[dict(r) for r in c.execute('SELECT * FROM '+table+' ORDER BY id')]
 imports={r['game_id']:json.loads(r['metadata']) for r in c.execute('SELECT game_id,metadata FROM game_imports')}
 for g in d['games']:
  g['results']=json.loads(g['results'])
  g['imported']=imports.get(g['id'])
 return d
def require(v,msg):
 if not v: raise ValueError(msg)
def integer(v,lo,hi):
 require(type(v) is int and lo<=v<=hi,'Invalid number'); return v
def validate_week_allowances(overrides,weeks):
 require(isinstance(overrides,dict),'Invalid weekly allowances')
 for week,allowance in overrides.items():
  require(isinstance(week,str) and week in {str(w) for w in range(1,weeks+1)},'Invalid allowance week')
  require(isinstance(allowance,dict) and set(allowance)<= {'budgetCents','cardLimit'},'Invalid weekly allowance')
  if 'budgetCents' in allowance: integer(allowance['budgetCents'],0,1000000)
  if 'cardLimit' in allowance: integer(allowance['cardLimit'],0,100)
 return {week:allowance for week,allowance in overrides.items() if allowance}

def week_allowance(s,week):
 override=s.get('weekAllowances',{}).get(str(week),{})
 return override.get('budgetCents',s['budget']*100),override.get('cardLimit',s['cardLimit'])

def budget_start_week(s,week):
 if week==1: return 1
 week1_rollover=s.get('week1Rollover',False)
 if s['rollover']: return 1 if week1_rollover else 2
 return 1 if week==2 and week1_rollover else week

def validate_upgrade_allowance(s,week,cost,recorded):
 spent={}
 used=0
 for record in recorded:
  w=record['week']
  spent[w]=spent.get(w,0)+record['cost']
  if w==week: used+=1
 _,limit=week_allowance(s,week)
 require(used<limit,f'Week {week} swap limit exceeded')
 last_week=max(week,max(spent,default=week)) if cost else week
 for w in range(week,last_week+1):
  start=budget_start_week(s,w)
  if start>week: continue
  remaining=sum(week_allowance(s,x)[0]-spent.get(x,0) for x in range(start,w+1))
  require(cost<=remaining,f'Week {w} upgrade budget exceeded')

def string(v,n=500):
 require(isinstance(v,str) and len(v)<=n,'Invalid text'); return v.strip()
def password_digest(password,salt):
 return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=32768,r=8,p=1,maxmem=64*1024*1024).hex()
def new_password(password):
 require(isinstance(password,str) and 8<=len(password)<=128,'Use a password of 8–128 characters')
 salt=secrets.token_hex(16)
 return salt,password_digest(password,salt)
def check_password(password,salt,digest):
 return isinstance(password,str) and len(password)<=128 and hmac.compare_digest(password_digest(password,salt),digest)
LOGIN_LIMIT=threading.Lock()
LOGIN_ATTEMPTS={}
def allow_login(ip):
 now=time.monotonic()
 with LOGIN_LIMIT:
  if len(LOGIN_ATTEMPTS)>1000:
   for key in list(LOGIN_ATTEMPTS):
    if now-LOGIN_ATTEMPTS[key][0]>60: LOGIN_ATTEMPTS.pop(key,None)
  if len(LOGIN_ATTEMPTS)>=10000 and ip not in LOGIN_ATTEMPTS: return False
  start,count=LOGIN_ATTEMPTS.get(ip,(now,0))
  if now-start>60: start,count=now,0
  if count>=10: return False
  LOGIN_ATTEMPTS[ip]=(start,count+1)
  return True
def commander_info(name):
 if not name: return ('','','','')
 try:
  req=Request('https://api.scryfall.com/cards/named?'+urlencode({'exact':name}),headers={'User-Agent':'PreconLeague/1.1 (league dashboard)','Accept':'application/json'})
  with urlopen(req,timeout=10) as response: card=json.load(response)
 except (URLError,TimeoutError,ValueError): raise ValueError('Could not find this commander on Scryfall. Check the exact card name or try again.')
 face=next(iter(card.get('card_faces',[])),{})
 art=card.get('image_uris',{}).get('art_crop') or face.get('image_uris',{}).get('art_crop','')
 if urlparse(art).scheme!='https' or urlparse(art).hostname!='cards.scryfall.io': art=''
 return (card['name'],art,card.get('scryfall_uri',''),card.get('artist') or face.get('artist',''))
CATALOG_LOCK=threading.Lock()
CATALOG_PATH=Path(DB).parent/'precons.json'
def remote_json(url,limit=8*1024*1024,timeout=20):
 req=Request(url,headers={'User-Agent':'PreconLeague/1.2 (league dashboard)','Accept':'application/json'})
 try:
  with urlopen(req,timeout=timeout) as response:
   raw=response.read(limit+1)
  require(len(raw)<=limit,'Catalog response too large')
  return json.loads(raw)
 except (URLError,TimeoutError,ValueError) as e: raise ValueError('Card or deck catalog unavailable. Please retry or enter details manually.') from e
def market_cents(value):
 try:
  amount=Decimal(str(value))
  if amount.is_finite() and amount>0:
   return max(1,int((amount*100).quantize(Decimal('1'))))
 except InvalidOperation:
  pass
 return None

TCGCSV_URL='https://tcgcsv.com/tcgplayer/1'
TCGCSV_LOCK=threading.Lock()
TCGCSV_WORKERS=ThreadPoolExecutor(max_workers=4,thread_name_prefix='tcgcsv')
TCGCSV_LAST_REQUEST=0.0

@lru_cache(maxsize=2)
def scryfall_tcgplayer_groups(cache_window):
 sets=remote_json('https://api.scryfall.com/sets',timeout=10)['data']
 groups={card_set['code']:card_set['tcgplayer_id'] for card_set in sets if card_set.get('tcgplayer_id')}
 for card_set in sets:
  parent_group=groups.get(card_set.get('parent_set_code'))
  if parent_group: groups.setdefault(card_set['code'],parent_group)
 return groups

@lru_cache(maxsize=768)
def tcgcsv_group_prices(group_id,cache_window):
 global TCGCSV_LAST_REQUEST
 # Space request starts while allowing several responses to download concurrently.
 with TCGCSV_LOCK:
  time.sleep(max(0,TCGCSV_LAST_REQUEST+.25-time.monotonic()))
  TCGCSV_LAST_REQUEST=time.monotonic()
 try:
  result=remote_json(f'{TCGCSV_URL}/{group_id}/prices',timeout=7)
 except ValueError as error:
  if isinstance(error.__cause__,HTTPError) and error.__cause__.code==404: return {}
  raise
 require(result.get('success') is True and isinstance(result.get('results'),list),'TCGCSV prices unavailable')
 prices={}
 for quote in result['results']:
  prices.setdefault(quote['productId'],[]).append((quote['subTypeName'],market_cents(quote.get('marketPrice'))))
 return prices

def scryfall_tcgplayer_products(name):
 products={}
 for page in range(1,101):
  query=urlencode({'q':'!"'+name.replace('"','')+'" game:paper','unique':'prints','include_multilingual':'true','page':page})
  try:
   result=remote_json('https://api.scryfall.com/cards/search?'+query,timeout=7)
  except ValueError as error:
   if page==1 and isinstance(error.__cause__,HTTPError) and error.__cause__.code==404: return products
   raise
  for card in result['data']:
   for key in ('tcgplayer_id','tcgplayer_etched_id'):
    product_id=card.get(key)
    if isinstance(product_id,int) and product_id>0:
     # Prefer the English card link when printings share a product ID.
     if product_id not in products or card.get('lang')=='en':
      products[product_id]={
       'set':card['set_name'],'number':card['collector_number'],'url':card['scryfall_uri'],
       'set_code':card['set'],'etched':key=='tcgplayer_etched_id',
      }
  if not result['has_more']: return products
  time.sleep(.12)
 raise ValueError('Too many pages of card printings')

@lru_cache(maxsize=128)
def cached_upgrade_prices(name,cache_window):
 products=scryfall_tcgplayer_products(name)
 if not products: return {'rows':[]}
 groups=scryfall_tcgplayer_groups(cache_window)
 group_ids={groups[product['set_code']] for product in products.values() if product['set_code'] in groups}
 prices={}
 for group_prices in TCGCSV_WORKERS.map(lambda group_id:tcgcsv_group_prices(group_id,cache_window),sorted(group_ids)):
  prices.update(group_prices)
 rows=[]
 for product_id,product in products.items():
  quotes=prices.get(product_id) or [('',None)]
  for subtype,cents in quotes:
   finish='Etched Foil' if product['etched'] else {'Normal':'Nonfoil'}.get(subtype,subtype)
   rows.append({'set':product['set'],'number':product['number'],'url':product['url'],
                'market_url':f'https://www.tcgplayer.com/product/{product_id}','finish':finish,'cents':cents})
 rows.sort(key=lambda row:(row['cents'] is None,row['cents'] or 0))
 return {'rows':rows}

def upgrade_prices(name):
 return cached_upgrade_prices(name,int(time.monotonic()//3600))

def deck_commanders(data):
 return list(dict.fromkeys(c['name'] for c in (data.get('commander') or []) if c.get('name')))
def enrich_catalog(decks):
 # Download the published archive once instead of issuing hundreds of requests.
 req=Request('https://mtgjson.com/api/v5/AllDeckFiles.zip',headers={'User-Agent':'PreconLeague/1.3 (league dashboard)'})
 with tempfile.TemporaryFile() as tmp:
  with urlopen(req,timeout=45) as response:
   size=0
   while True:
    chunk=response.read(1024*1024)
    if not chunk: break
    size+=len(chunk); require(size<=256*1024*1024,'Deck archive exceeds download limit'); tmp.write(chunk)
  tmp.seek(0)
  with zipfile.ZipFile(tmp) as archive:
   members={Path(m.filename).name:m for m in archive.infolist() if not m.is_dir()}
   for deck in decks:
    filename=deck['file']
    member=members.get(filename if filename.endswith('.json') else filename+'.json')
    if member is None or member.file_size>8*1024*1024: continue
    data=json.loads(archive.read(member))
    deck['commanders']=deck_commanders(data.get('data',data))
 return decks
def precon_catalog():
 with CATALOG_LOCK:
  cached=[]
  try:
   if CATALOG_PATH.exists(): cached=json.loads(CATALOG_PATH.read_text())
  except (OSError,ValueError): pass
  if cached and all('commanders' in d for d in cached) and time.time()-CATALOG_PATH.stat().st_mtime<86400: return cached
  try:
   data=remote_json('https://mtgjson.com/api/v5/DeckList.json')['data']
   decks=[{'name':d['name'],'code':d.get('code',''),'file':d['fileName'],'date':d.get('releaseDate') or ''} for d in data if 'commander' in d.get('type','').lower() and d.get('fileName')]
   require(decks,'No Commander decks found')
   decks.sort(key=lambda d:(d['date'],d['name']),reverse=True)
   try:
    enrich_catalog(decks)
   except (URLError,TimeoutError,OSError,ValueError,zipfile.BadZipFile,KeyError):
    pass
   # Reuse old commander metadata on partial failures.
   old={d['file']:d.get('commanders') for d in cached}
   for d in decks:
    if 'commanders' not in d and old.get(d['file']) is not None: d['commanders']=old[d['file']]
   if not all('commanders' in d for d in decks):
    # Fallback for missing archive entries; bounded parallel requests.
    from concurrent.futures import ThreadPoolExecutor
    def fill(d):
     try:
      filename=d['file'].removesuffix('.json')
      data=remote_json('https://mtgjson.com/api/v5/decks/'+quote(filename,safe='')+'.json')['data']
      d['commanders']=deck_commanders(data)
     except (ValueError,KeyError,TypeError): pass
    missing=[d for d in decks if 'commanders' not in d]
    # Avoid a lengthy request storm if the upstream is unavailable.
    if len(missing)<=12:
     with ThreadPoolExecutor(max_workers=3) as pool: list(pool.map(fill,missing))
   temp=CATALOG_PATH.with_suffix('.tmp')
   temp.write_text(json.dumps(decks)); temp.replace(CATALOG_PATH)
   return decks
  except (ValueError,OSError,KeyError,TypeError):
   if cached: return cached
   raise ValueError('Precon catalog unavailable. Enter the precon manually.')
def art_options(name):
 require(name and len(name)<=200,'Enter a commander name first')
 result=remote_json('https://api.scryfall.com/cards/search?'+urlencode({'q':'!"'+name.replace('"','')+'"','unique':'art','order':'released','dir':'desc'}))
 options=[]
 for card in result.get('data',[]):
  face=next(iter(card.get('card_faces',[])),{})
  art=card.get('image_uris',{}).get('art_crop') or face.get('image_uris',{}).get('art_crop','')
  if urlparse(art).scheme=='https' and urlparse(art).hostname=='cards.scryfall.io':
   options.append({'id':card['id'],'art':art,'set':card.get('set_name',''),'number':card.get('collector_number',''),'artist':card.get('artist') or face.get('artist',''),'name':card['name']})
 from concurrent.futures import ThreadPoolExecutor
 def materialize(option):
  try:
   option['art']=local_art(option['art'])
   return option
  except (ValueError,URLError,TimeoutError,OSError) as e:
   print('Artwork download failed:',str(e),flush=True)
   return None
 with ThreadPoolExecutor(max_workers=4) as pool:
  ready=[o for o in pool.map(materialize,options) if o is not None]
 require(ready or not options,'The server could not download the commander artwork. Check the container logs and outbound internet connection.')
 return ready
def selected_art(name,printing):
 require(re.fullmatch(r'[0-9a-fA-F-]{36}',printing),'Invalid artwork selection')
 card=remote_json('https://api.scryfall.com/cards/'+printing)
 require(card.get('name','').casefold()==name.casefold(),'Artwork must belong to the selected commander')
 face=next(iter(card.get('card_faces',[])),{})
 art=card.get('image_uris',{}).get('art_crop') or face.get('image_uris',{}).get('art_crop','')
 require(urlparse(art).scheme=='https' and urlparse(art).hostname=='cards.scryfall.io','No artwork available for this printing')
 return (card['name'],art,card.get('scryfall_uri',''),card.get('artist') or face.get('artist',''))
ART_CACHE=Path(DB).parent/'art-cache'
ART_CACHE.mkdir(exist_ok=True)
ART_LIMIT=8*1024*1024
ART_LOCKS=[threading.Lock() for _ in range(32)]
ART_DOWNLOADS=threading.BoundedSemaphore(4)
ART_PATH=re.compile(r'/art_crop/(?:front|back)/[0-9a-f]/[0-9a-f]/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jpg')
def valid_art_url(url):
 u=urlparse(url)
 return u.scheme=='https' and u.netloc=='cards.scryfall.io' and bool(ART_PATH.fullmatch(u.path)) and not u.params and not u.fragment and (not u.query or bool(re.fullmatch(r'[0-9]{1,20}',u.query)))
class NoArtRedirect(HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs): return None
def cached_art(url):
 require(valid_art_url(url),'Invalid artwork URL')
 key=hashlib.sha256(url.encode()).hexdigest()
 path=ART_CACHE/(key+'.jpg')
 with ART_LOCKS[int(key[:2],16)%len(ART_LOCKS)]:
  if path.is_file(): return path
  with ART_DOWNLOADS:
   req=Request(url,headers={'User-Agent':'PreconLeague/1.4 (league dashboard)','Accept':'image/jpeg'})
   with build_opener(NoArtRedirect()).open(req,timeout=15) as response:
    require(response.headers.get_content_type()=='image/jpeg','Invalid artwork response')
    data=response.read(ART_LIMIT+1)
   require(0<len(data)<=ART_LIMIT and data.startswith(b'\xff\xd8\xff'),'Invalid artwork image')
   with tempfile.NamedTemporaryFile(dir=ART_CACHE,delete=False) as tmp:
    tmp.write(data); tmp_path=Path(tmp.name)
   try: tmp_path.replace(path)
   finally: tmp_path.unlink(missing_ok=True)
  return path
def local_art(source):
 if not source: return ''
 if re.fullmatch(r'/art/[0-9a-f]{64}\.jpg',source):
  require((ART_CACHE/Path(source).name).is_file(),'Cached artwork file is missing')
  return source
 path=cached_art(source)
 return '/art/'+path.name
def backfill_art(c,players):
 for player in players:
  source=player.get('art','')
  if not source: continue
  try: player['art']=local_art(source)
  except (ValueError,URLError,TimeoutError,OSError) as e:
   print('Artwork backfill failed for player',player['id'],str(e),flush=True)
   player['art']=''
   player['art_error']='Server could not download artwork'
def sync_authorized(headers):
 secret=os.getenv('LEAGUE_SYNC_TOKEN','')
 supplied=headers.get('Authorization','')
 return len(secret)>=32 and hmac.compare_digest(supplied.encode(),('Bearer '+secret).encode())
def achievement_type(rule):
 return 'once' if rule['id'] in ('play','win') else rule.get('frequency','repeatable')
def apply_achievement_counts(results,rules,distribution):
 require(isinstance(distribution,dict) and set(distribution)=={str(row['player']) for row in results},'Invalid game roster')
 available={rule['id']:rule for rule in rules}
 for row in results:
  updates=distribution[str(row['player'])]
  require(isinstance(updates,dict),'Invalid awards')
  saved={a['id']:a for a in row['awards']}
  for rid,value in updates.items():
   require(rid in saved or rid in available or rid=='__manual_points','Unknown achievement')
   rule=saved.get(rid) or available.get(rid) or {'id':rid,'name':'Manual adjustment','points':1}
   if rid=='__manual_points':
    integer(value,-10000,10000)
   else:
    frequency=achievement_type({**rule,'frequency':available.get(rid,{}).get('frequency',achievement_type(rule))})
    integer(value,0,1 if frequency=='once' else 100)
   if rid not in saved:
    if not value: continue
    award={'id':rid,'name':rule['name'],'points':rule['points'],'count':0}
    row['awards'].append(award); saved[rid]=award
   award=saved[rid]
   if rid in ('play','win'):
    award['awarded_points']=value*award['points']
   elif rid=='__manual_points':
    award['count']=value; award.pop('awarded_points',None)
   else:
    award['count']=value; award['frequency']=frequency; award.pop('awarded_points',None)
  row['total']=sum(award_total(a) for a in row['awards'])
 return results
def award_total(a):
 return a.get('awarded_points',a['count']*a['points'])
def apply_point_distribution(results, rules, distribution):
 require(isinstance(distribution,dict),'Invalid point distribution')
 require(set(distribution)=={str(row['player']) for row in results},'Game roster changed; reopen game details')
 for row in results:
  updates=distribution[str(row['player'])]
  require(isinstance(updates,dict),'Invalid player points')
  saved={a['id']:a for a in row['awards']}
  available={**{rule['id']:rule for rule in rules},'__manual_points':{'id':'__manual_points','name':'Manual points adjustment','points':1}}
  for rid,value in updates.items():
   integer(value,-10000,10000)
   require(rid in saved or rid in available,'Unknown scoring rule; reopen game details')
   if rid not in saved:
    if value==0: continue
    rule=available[rid]
    award={'id':rid,'name':rule['name'],'points':rule['points'],'count':0}
    row['awards'].append(award); saved[rid]=award
   award=saved[rid]
   if value==award_total(award): continue
   # The recorded result/count is independent of the points awarded.
   award['awarded_points']=value
  row['total']=sum(award_total(a) for a in row['awards'])
 return results
def sync_game(c,d):
 key=string(d['source_key'],180)
 require(re.fullmatch(r'(convoke|manual):[0-9a-f-]{36}',key),'Invalid source game ID')
 s=settings(c); week=integer(d['week'],1,s['weeks'])
 stamp=string(d['played_on'],40); datetime.fromisoformat(stamp.replace('Z','+00:00'))
 notes=string(d.get('notes',''),5000)
 rows=d['players']; require(isinstance(rows,list) and 2<=len(rows)<=4,'Map 2–4 league players')
 draw=d.get('draw',False); require(type(draw) is bool,'Invalid draw')
 ids=set(); winner_count=0; lineup=[]
 for row in rows:
  pid=integer(row['player'],1,10**9)
  require(pid not in ids and c.execute('SELECT 1 FROM players WHERE id=? AND active=1',(pid,)).fetchone(),'Map each participant to a different active league player')
  ids.add(pid); win=row['winner']; require(type(win) is bool,'Invalid winner'); winner_count+=int(win)
  lineup.append({'player':pid,'winner':win,'commander':string(row.get('commander',''),240)})
 require(winner_count==(0 if draw else 1),'Record exactly one winner or an explicit draw before syncing')
 existing=c.execute('SELECT game_id FROM game_imports WHERE source_key=?',(key,)).fetchone()
 old={}
 if existing:
  record=c.execute('SELECT results FROM games WHERE id=?',(existing['game_id'],)).fetchone()
  old={r['player']:r for r in json.loads(record['results'])}
  require(set(old)==ids,'This source game is already linked to a different league lineup. Remove the existing league game before remapping.')
 rules={r['id']:r for r in s['scoring']}
 results=[]
 for p in lineup:
  previous=old.get(p['player'])
  awards=[]
  if previous:
   for a in previous['awards']:
    a=dict(a)
    if a['id']=='play': a['count']=1
    if a['id']=='win': a['count']=int(p['winner'])
    awards.append(a)
  else:
   for rid,rule in rules.items():
    awards.append({'id':rid,'name':rule['name'],'points':rule['points'],'frequency':achievement_type(rule),'count':1 if rid=='play' else int(p['winner']) if rid=='win' else 0})
  results.append({'player':p['player'],'winner':p['winner'],'awards':awards,'total':sum(award_total(a) for a in awards)})
 meta={'source':'PodMetrics','title':string(d.get('title',''),160),'played_on':stamp,'draw':draw,'players':lineup}
 for k in ('duration','turns','bracket'):
  v=d.get(k); meta[k]=None if v is None else integer(v,1,5 if k=='bracket' else 100000)
 if existing:
  gid=existing['game_id']; c.execute('UPDATE games SET week=?,date=?,notes=?,results=? WHERE id=?',(week,stamp[:10],notes,json.dumps(results),gid))
  c.execute('UPDATE game_imports SET metadata=? WHERE game_id=?',(json.dumps(meta),gid))
 else:
  gid=c.execute('INSERT INTO games(week,date,notes,results) VALUES(?,?,?,?)',(week,stamp[:10],notes,json.dumps(results))).lastrowid
  c.execute('INSERT INTO game_imports VALUES(?,?,?)',(key,gid,json.dumps(meta)))
 return {'ok':True,'game_id':gid,'updated':bool(existing)}
def discord_json(url,data=None,headers=None):
 req=Request(url,data=data,headers={'User-Agent':'PreconLeague/1.5','Accept':'application/json'})
 with build_opener(NoArtRedirect()).open(req,timeout=15) as response:
  return json.loads(response.read(1024*1024))
def discord_avatar(user):
 uid=str(user['id']); avatar=user.get('avatar') or ''
 require(re.fullmatch(r'[0-9]{15,22}',uid),'Invalid Discord identity')
 if avatar:
  require(re.fullmatch(r'(?:a_)?[0-9a-f]{32}',avatar),'Invalid Discord avatar')
  url='https://cdn.discordapp.com/avatars/'+uid+'/'+avatar+'.png?size=128'
 else:
  disc=str(user.get('discriminator','0'))
  idx=(int(uid)>>22)%6 if disc=='0' else int(disc)%5
  url='https://cdn.discordapp.com/embed/avatars/'+str(idx)+'.png'
 filename=discord_digest(url)+'.png'; path=DISCORD_DIR/filename
 if not path.is_file():
  with build_opener(NoArtRedirect()).open(Request(url,headers={'User-Agent':'PreconLeague/1.5','Accept':'image/png'}),timeout=15) as response:
   raw=response.read(1024*1024+1)
  require(len(raw)<=1024*1024 and raw.startswith(bytes.fromhex('89504e470d0a1a0a')),'Invalid Discord avatar image')
  with tempfile.NamedTemporaryFile(dir=DISCORD_DIR,delete=False) as tmp:
   tmp.write(raw); temporary=Path(tmp.name)
  try: temporary.replace(path)
  finally: temporary.unlink(missing_ok=True)
 return '/discord-avatar/'+filename
class Handler(BaseHTTPRequestHandler):
 def redirect(self,location):
  self.send_response(303); self.send_header('Location',location); self.send_header('Cache-Control','no-store'); self.send_header('Referrer-Policy','no-referrer'); self.send_header('Content-Length','0'); self.end_headers()
 def log_message(self,format,*args):
  # OAuth callback query strings contain short-lived authorization codes.
  if self.path.startswith('/auth/discord/callback'): return
  super().log_message(format,*args)
 def discord_callback(self):
  try:
   config=discord_config(); require(config,'Discord linking is not configured')
   q=parse_qs(urlparse(self.path).query); state=q.get('state',[''])[0]; code=q.get('code',[''])[0]
   require(state and len(state)<=128 and code and len(code)<=2048,'Discord authorization cancelled or invalid')
   with closing(connect()) as c,c:
    c.execute('BEGIN IMMEDIATE')
    pid=self.player_id(c); row=c.execute('SELECT * FROM discord_states WHERE state_hash=?',(discord_digest(state),)).fetchone()
    require(pid is not None and row and row['player_id']==pid and row['expires']>time.time() and hmac.compare_digest(row['session_hash'],discord_digest(self.token())),'Discord authorization expired or session changed')
    c.execute('DELETE FROM discord_states WHERE state_hash=?',(discord_digest(state),))
   cid,secret,redirect=config
   token=discord_json('https://discord.com/api/v10/oauth2/token',urlencode({'client_id':cid,'client_secret':secret,'grant_type':'authorization_code','code':code,'redirect_uri':redirect}).encode(),{'Content-Type':'application/x-www-form-urlencoded'})
   user=discord_json('https://discord.com/api/v10/users/@me',headers={'Authorization':'Bearer '+token['access_token']})
   uid=string(user['id'],32); username=string(user['username'],100); global_name=string(user.get('global_name') or '',100)
   avatar=discord_avatar(user)
   with closing(connect()) as c,c:
    c.execute('BEGIN IMMEDIATE')
    require(self.player_id(c)==pid,'League session changed')
    require(not c.execute('SELECT 1 FROM discord_profiles WHERE discord_id=? AND player_id<>?',(uid,pid)).fetchone(),'Discord account already linked to another player')
    c.execute('INSERT INTO discord_profiles VALUES (?,?,?,?,?) ON CONFLICT(player_id) DO UPDATE SET discord_id=excluded.discord_id,username=excluded.username,global_name=excluded.global_name,avatar=excluded.avatar',(pid,uid,username,global_name,avatar))
   return self.redirect('/?discord=linked')
  except (ValueError,KeyError,TypeError,URLError,OSError,sqlite3.Error):
   print('Discord linking failed; verify OAuth configuration, session and CDN access',flush=True)
   return self.redirect('/?discord=failed')
 def reply(self,status,data,headers={}):
  raw=json.dumps(data).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(raw))); [self.send_header(k,v) for k,v in headers.items()]; self.end_headers(); self.wfile.write(raw)
 def token(self):
  return next((x.strip()[8:] for x in self.headers.get('Cookie','').split(';') if x.strip().startswith('session=')),'')
 def session(self,c):
  return c.execute('SELECT player_id FROM login_sessions WHERE token=? AND expires>? AND (player_id IS NULL OR EXISTS (SELECT 1 FROM players WHERE id=login_sessions.player_id AND active=1))',(self.token(),int(time.time()))).fetchone()
 def admin(self,c):
  session=self.session(c)
  return session is not None and session['player_id'] is None
 def player_id(self,c):
  session=self.session(c)
  return session['player_id'] if session is not None else None
 def cookie(self,token,age):
  return f'session={token}; Max-Age={age}; HttpOnly; SameSite=Lax; Path=/'+('; Secure' if os.getenv('SECURE_COOKIE')=='1' else '')
 def do_GET(self):
  p=urlparse(self.path).path
  if p=='/auth/discord/callback': return self.discord_callback()
  if re.fullmatch(r'/discord-avatar/[0-9a-f]{64}\.png',p):
   path=DISCORD_DIR/Path(p).name
   with closing(connect()) as c:
    allowed=c.execute('SELECT 1 FROM discord_profiles WHERE avatar=?',(p,)).fetchone()
   if not allowed or not path.is_file(): return self.reply(404,{'error':'Avatar not found'})
   raw=path.read_bytes(); self.send_response(200); self.send_header('Content-Type','image/png'); self.send_header('Cache-Control','no-cache'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  if p in ('/favicon.ico','/branding/logo.png','/branding/icon.png'):
   filename='logo.png' if p.endswith('/logo.png') else 'icon.png'
   path=BRAND_DIR/filename
   if not path.is_file(): return self.reply(404,{'error':'Branding image not configured'})
   raw=path.read_bytes()
   self.send_response(200); self.send_header('Content-Type','image/png'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','no-cache'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  if p=='/api/integration/roster':
   if not sync_authorized(self.headers): return self.reply(403,{'error':'Invalid integration token'})
   with closing(connect()) as c:
    week=c.execute('SELECT MAX(week) FROM (SELECT week FROM games UNION ALL SELECT week FROM upgrades)').fetchone()[0] or 1
    return self.reply(200,{'players':attach_discord(c,[dict(r) for r in c.execute('SELECT id,name,commander FROM players WHERE active=1 ORDER BY name')],integration=True),'weeks':settings(c)['weeks'],'week':week})
  if p.startswith('/art/'):
   if not re.fullmatch(r'/art/[0-9a-f]{64}\.jpg',p): return self.reply(404,{'error':'Not found'})
   path=ART_CACHE/Path(p).name
   if not path.is_file(): return self.reply(404,{'error':'Cached artwork not found'})
   try:
    raw=path.read_bytes()
    etag='"'+path.stem+'"'
    if self.headers.get('If-None-Match')==etag:
     self.send_response(304); self.send_header('ETag',etag); self.end_headers(); return
    self.send_response(200); self.send_header('Content-Type','image/jpeg'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','public, max-age=31536000, immutable'); self.send_header('ETag',etag); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
   except OSError as e:
    print('Cached artwork read failed:',str(e),flush=True)
  elif p=='/api/art-image':
   # Backward compatibility for old tabs: fetch and redirect to the local file.
   try:
    url=parse_qs(urlparse(self.path).query).get('url',[''])[0]
    require(len(url)<=512 and valid_art_url(url),'Invalid artwork URL')
    with closing(connect()) as c:
     allowed=c.execute('SELECT 1 FROM players WHERE art=?',(url,)).fetchone()
     if not allowed and not self.admin(c) and self.player_id(c) is None: return self.reply(403,{'error':'Login required'})
    location=local_art(url)
    self.send_response(302); self.send_header('Location',location); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length','0'); self.end_headers()
   except (ValueError,URLError,TimeoutError,OSError) as e:
    print('Artwork download failed:',str(e),flush=True); self.reply(502,{'error':'Artwork unavailable'})
  elif p=='/api/state':
   with closing(connect()) as c:
    admin=self.admin(c); pid=self.player_id(c)
    data={**state(c),'admin':admin,'me':pid}
    if admin: data['accounts']=[dict(r) for r in c.execute('SELECT player_id,username,password_hash<>"" AS password_set FROM accounts')]
    data['discord_enabled']=bool(discord_config())
    attach_discord(c,data['players'],admin,pid)
    backfill_art(c,data['players'])
    self.reply(200,data)
  elif p=='/api/upgrade-prices':
   with closing(connect()) as c:
    if not self.admin(c): return self.reply(403,{'error':'Administrator login required'})
   name=parse_qs(urlparse(self.path).query).get('name',[''])[0].strip()
   if not 2<=len(name)<=200: return self.reply(400,{'error':'Invalid card name'})
   try:
    prices=upgrade_prices(name)
   except (URLError,TimeoutError,ValueError,KeyError,TypeError):
    return self.reply(502,{'error':'TCGplayer Market Prices are unavailable.'})
   return self.reply(200,prices)
  elif p=='/api/card-autocomplete':
   with closing(connect()) as c:
    if not self.admin(c): return self.reply(403,{'error':'Administrator login required'})
   name=parse_qs(urlparse(self.path).query).get('q',[''])[0].strip()
   if len(name)<2: return self.reply(200,{'cards':[]})
   if len(name)>200: return self.reply(400,{'error':'Card name is too long'})
   try:
    result=remote_json('https://api.scryfall.com/cards/autocomplete?'+urlencode({'q':name}),limit=65536,timeout=5)
   except ValueError:
    return self.reply(502,{'error':'Card search is temporarily unavailable'})
   return self.reply(200,{'cards':result['data'][:10]})
  elif p in ('/api/precons','/api/precon-detail','/api/commander-art'):
   with closing(connect()) as c:
    if not self.admin(c) and self.player_id(c) is None: return self.reply(403,{'error':'Login required'})
   try:
    q=parse_qs(urlparse(self.path).query)
    if p=='/api/precons': return self.reply(200,{'decks':precon_catalog()})
    if p=='/api/precon-detail':
     filename=q.get('file',[''])[0]
     deck=next((d for d in precon_catalog() if d['file']==filename),None)
     require(deck,'Unknown precon')
     if 'commanders' in deck: return self.reply(200,{'commanders':deck['commanders']})
     data=remote_json('https://mtgjson.com/api/v5/decks/'+quote(filename.removesuffix('.json'),safe='')+'.json')['data']
     return self.reply(200,{'commanders':deck_commanders(data)})
    return self.reply(200,{'art':art_options(q.get('name',[''])[0])})
   except (ValueError,KeyError,TypeError,OSError) as e: return self.reply(400,{'error':str(e)})
  elif p in ['/','/index.html']:
   raw=Path(__file__).with_name('index.html').read_bytes(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
  else: self.reply(404,{'error':'Not found'})
 def do_POST(self):
  try:
   path=urlparse(self.path).path
   if path in ('/api/branding/logo','/api/branding/icon'):
    with closing(connect()) as c:
     if not self.admin(c): return self.reply(403,{'error':'Admin login required'})
    require(self.headers.get('Content-Type','').split(';')[0]=='image/png','Choose a PNG image')
    require(self.headers.get('Sec-Fetch-Site')!='cross-site','Cross-site upload not allowed')
    n=int(self.headers.get('Content-Length',0)); require(45<=n<=4*1024*1024,'PNG must be smaller than 4 MiB')
    raw=self.rfile.read(n)
    require(len(raw)==n and raw.startswith(bytes.fromhex('89504e470d0a1a0a')) and raw[12:16]==b'IHDR','Invalid PNG image')
    w,h=struct.unpack('>II',raw[16:24]); require(1<=w<=2048 and 1<=h<=2048,'Image dimensions must not exceed 2048 pixels')
    require(raw[-12:]==bytes.fromhex('0000000049454e44ae426082'),'Incomplete PNG image')
    kind=path.rsplit('/',1)[1]
    with tempfile.NamedTemporaryFile(dir=BRAND_DIR,delete=False) as tmp:
     tmp.write(raw); temporary=Path(tmp.name)
    try: temporary.replace(BRAND_DIR/BRAND_FILES[kind])
    finally: temporary.unlink(missing_ok=True)
    return self.reply(200,{'ok':True,'branding':branding()})
   require(self.headers.get('Content-Type','').split(';')[0]=='application/json','JSON required'); n=int(self.headers.get('Content-Length',0)); require(0<n<=1000000,'Invalid request size'); d=json.loads(self.rfile.read(n)); p=urlparse(self.path).path
   with closing(connect()) as c, c:
    if p in ('/api/integration/game','/api/integration/unlink'):
     if not sync_authorized(self.headers): return self.reply(403,{'error':'Invalid integration token'})
     c.execute('BEGIN IMMEDIATE')
     if p.endswith('/unlink'):
      key=string(d['source_key'],180)
      linked=c.execute('SELECT game_id FROM game_imports WHERE source_key=?',(key,)).fetchone()
      if linked: c.execute('DELETE FROM games WHERE id=?',(linked['game_id'],))
      result={'ok':True,'removed':bool(linked)}
     else: result=sync_game(c,d)
     c.commit(); return self.reply(200,result)
    if p=='/api/login':
     if not allow_login(self.client_address[0]): return self.reply(429,{'error':'Too many login attempts. Try again in a minute.'})
     password=d.get('password',''); username=string(d.get('username',''),64)
     c.execute('BEGIN IMMEDIATE')
     pid=None
     if 'player_id' in d:
      selected=integer(d['player_id'],1,10**9)
      selected_account=c.execute('SELECT a.username FROM accounts a JOIN players p ON p.id=a.player_id WHERE p.id=? AND p.active=1',(selected,)).fetchone()
      if not selected_account: return self.reply(400,{'error':'This player has no login yet. Ask your league administrator to create one.'})
      username=selected_account['username']
     if d.get('identify'):
      pending=c.execute("SELECT a.password_hash FROM accounts a JOIN players p ON p.id=a.player_id WHERE a.username=? AND p.active=1",(username,)).fetchone()
      return self.reply(200,{'setup_required':True} if pending and not pending[0] else {'password_required':True})
     if username.lower()=='admin':
      valid=isinstance(password,str) and len(password)<=1024 and hmac.compare_digest(password.encode(),PASSWORD.encode())
     else:
      account=c.execute('SELECT a.* FROM accounts a JOIN players p ON p.id=a.player_id WHERE a.username=? AND p.active=1',(username,)).fetchone()
      if account and not account['password_hash']:
       if not d.get('setup'): return self.reply(200,{'setup_required':True})
       require(password==d.get('confirm'),'Passwords do not match')
       salt,hashed=new_password(password)
       c.execute("UPDATE accounts SET salt=?,password_hash=? WHERE player_id=? AND password_hash=''",(salt,hashed,account['player_id']))
       valid=True
      else:
       require(not d.get('setup'),'Password already configured. Sign in normally.')
       valid=check_password(password,account['salt'] if account else '0'*32,account['password_hash'] if account else '0'*64)
      if account: pid=account['player_id']
     if not valid: return self.reply(403,{'error':'Incorrect username or password'})
     t=secrets.token_urlsafe(32); age=7*86400
     c.execute('DELETE FROM login_sessions WHERE token=? OR expires<?',(self.token(),int(time.time())))
     c.execute('INSERT INTO login_sessions VALUES(?,?,?)',(t,pid,int(time.time())+age)); c.commit()
     return self.reply(200,{'ok':True},{'Set-Cookie':self.cookie(t,age)})
    admin=self.admin(c); me=self.player_id(c)
    if not admin and me is None: return self.reply(403,{'error':'Login required'})
    if not admin and p not in ('/api/logout','/api/profile','/api/change-password','/api/aliases','/api/discord/start','/api/discord/unlink'): return self.reply(403,{'error':'Admin login required'})
    c.execute('BEGIN IMMEDIATE')
    admin=self.admin(c); me=self.player_id(c)
    if not admin and me is None: return self.reply(403,{'error':'Login required'})
    if not admin and p not in ('/api/logout','/api/profile','/api/change-password','/api/aliases','/api/discord/start','/api/discord/unlink'): return self.reply(403,{'error':'Admin login required'})
    s=settings(c)
    if p=='/api/logout':
     c.execute('DELETE FROM login_sessions WHERE token=?',(self.token(),)); c.commit(); return self.reply(200,{'ok':True},{'Set-Cookie':self.cookie('',0)})
    elif p=='/api/discord/start':
     require(me is not None,'Sign in as a league player to link Discord')
     config=discord_config(); require(config,'Discord integration is not configured')
     cid,secret,redirect=config; state=secrets.token_urlsafe(32)
     c.execute('DELETE FROM discord_states WHERE expires<? OR player_id=?',(int(time.time()),me))
     c.execute('INSERT INTO discord_states VALUES (?,?,?,?)',(discord_digest(state),me,discord_digest(self.token()),int(time.time())+600))
     c.commit()
     return self.reply(200,{'url':'https://discord.com/oauth2/authorize?'+urlencode({'client_id':cid,'redirect_uri':redirect,'response_type':'code','scope':'identify','state':state,'prompt':'consent'})})
    elif p=='/api/discord/unlink':
     pid=integer(d['id'],1,10**9) if admin else me
     require(pid is not None,'Player login required')
     c.execute('DELETE FROM discord_profiles WHERE player_id=?',(pid,))
     c.execute('DELETE FROM discord_states WHERE player_id=?',(pid,))
    elif p=='/api/aliases':
     pid=integer(d['id'],1,10**9) if admin else me
     require(c.execute('SELECT 1 FROM players WHERE id=?',(pid,)).fetchone(),'Unknown player')
     raw=string(d.get('names',''),2000)
     names=list(dict.fromkeys(x.strip() for x in raw.splitlines() if x.strip()))
     require(len(names)<=20 and all(len(x)<=100 for x in names),'Use up to 20 alternate names, 100 characters each')
     c.execute('INSERT INTO player_aliases VALUES (?,?) ON CONFLICT(player_id) DO UPDATE SET names=excluded.names',(pid,json.dumps(names)))
    elif p in ('/api/remove-player','/api/restore-player'):
     pid=integer(d['id'],1,10**9)
     old=c.execute('SELECT * FROM players WHERE id=?',(pid,)).fetchone(); require(old,'Unknown player')
     if p=='/api/remove-player':
      c.execute('UPDATE players SET active=0 WHERE id=?',(pid,))
      c.execute('DELETE FROM login_sessions WHERE player_id=?',(pid,))
     else:
      require(not old['active'],'Player already active')
      require(c.execute('SELECT COUNT(*) FROM players WHERE active=1').fetchone()[0]<4,'All four active player slots are filled')
      c.execute('UPDATE players SET active=1 WHERE id=?',(pid,))
    elif p=='/api/account':
     pid=integer(d['id'],1,10**9); require(c.execute('SELECT 1 FROM players WHERE id=?',(pid,)).fetchone(),'Unknown player')
     username=string(d['username'],64).lower(); require(re.fullmatch(r'[a-z0-9_.-]{3,64}',username) and username!='admin','Choose a username of 3–64 letters, digits, dots, underscores or hyphens (not admin)')
     old=c.execute('SELECT * FROM accounts WHERE player_id=?',(pid,)).fetchone()
     if d.get('password'): salt,digest=new_password(d['password'])
     elif old and not d.get('reset'): salt,digest=old['salt'],old['password_hash']
     else: salt,digest='',''
     c.execute('INSERT INTO accounts VALUES(?,?,?,?) ON CONFLICT(player_id) DO UPDATE SET username=excluded.username,salt=excluded.salt,password_hash=excluded.password_hash',(pid,username,salt,digest))
     c.execute('DELETE FROM login_sessions WHERE player_id=?',(pid,))
    elif p=='/api/change-password':
     require(me is not None,'Player login required'); account=c.execute('SELECT * FROM accounts WHERE player_id=?',(me,)).fetchone()
     require(account and check_password(d.get('current',''),account['salt'],account['password_hash']),'Incorrect current password')
     salt,digest=new_password(d['password']); c.execute('UPDATE accounts SET salt=?,password_hash=? WHERE player_id=?',(salt,digest,me))
     c.execute('DELETE FROM login_sessions WHERE player_id=? AND token<>?',(me,self.token()))
    elif p in ('/api/player','/api/edit-player','/api/profile'):
     name=string(d['name'],100); deck=string(d['deck'],200); require(name and deck,'Name and deck required'); link=string(d.get('link',''),1000)
     if link:
      u=urlparse(link)
      require(u.scheme=='https' and u.hostname in ('archidekt.com','www.archidekt.com','moxfield.com','www.moxfield.com') and not u.username and not u.password and u.path.startswith('/decks/') and len(u.path.strip('/').split('/'))>=2,'Use an HTTPS Archidekt or Moxfield deck URL')
     commander=string(d.get('commander',''),200)
     old=None
     if p in ('/api/edit-player','/api/profile'):
      require(p!='/api/profile' or me is not None,'Player login required')
      pid=me if p=='/api/profile' else integer(d['id'],1,10**9); old=c.execute('SELECT * FROM players WHERE id=?',(pid,)).fetchone(); require(old,'Unknown player')
     else: require(c.execute('SELECT COUNT(*) FROM players WHERE active=1').fetchone()[0]<4,'All four player slots are filled')
     printing=string(d.get('art_printing',''),64)
     info=selected_art(commander,printing) if printing else tuple(old[k] for k in ('commander','art','card_url','artist')) if old and old['commander']==commander and old['art'] else commander_info(commander)
     if info[1]:
      try: local_art(info[1])
      except (ValueError,URLError,TimeoutError,OSError) as e:
       print('Artwork save failed:',str(e),flush=True); raise ValueError('Server could not download artwork. Check container logs and retry.') from e
     if old: c.execute('UPDATE players SET name=?,deck=?,link=?,commander=?,art=?,card_url=?,artist=? WHERE id=?',(name,deck,link,*info,pid))
     else: c.execute('INSERT INTO players(name,deck,link,commander,art,card_url,artist) VALUES(?,?,?,?,?,?,?)',(name,deck,link,*info))
    elif p=='/api/settings':
     name=string(d['name'],100); require(name,'League name required'); integer(d['weeks'],1,52); integer(d['budget'],0,10000); integer(d['cardLimit'],0,100); require(type(d['rollover']) is bool,'Invalid rollover'); string(d['rules'],20000); require(isinstance(d['scoring'],list) and len(d['scoring'])<=50,'Invalid scoring'); ids=set()
     d.setdefault('week1Rollover',s.get('week1Rollover',False))
     require(type(d['week1Rollover']) is bool,'Invalid Week 1 rollover')
     overrides=d.get('weekAllowances')
     if 'weekAllowances' not in d:
      overrides={str(w):s.get('weekAllowances',{}).get(str(w),{}) for w in range(1,d['weeks']+1)}
     d['weekAllowances']=validate_week_allowances(overrides,d['weeks'])
     for r in d['scoring']:
      require(string(r['id'],100) and r['id'] not in ids and r['id']!='__manual_points' and string(r['name'],100),'Invalid scoring rule'); ids.add(r['id']); integer(r['points'],-100,100); require(r.get('frequency','repeatable') in ('once','repeatable'),'Invalid achievement frequency'); r['frequency']=achievement_type(r)
     maxweek=c.execute('SELECT MAX(week) FROM (SELECT week FROM games UNION ALL SELECT week FROM upgrades)').fetchone()[0] or 1; require(d['weeks']>=maxweek,'Cannot shorten league below recorded week'); c.execute('UPDATE settings SET data=? WHERE id=1',(json.dumps(d),))
    elif p=='/api/sample-game':
     existing=c.execute("SELECT game_id FROM game_imports WHERE source_key='sample:league-test'").fetchone()
     if existing: return self.reply(200,{'ok':True,'game_id':existing['game_id']})
     players=c.execute('SELECT id,commander FROM players WHERE active=1 ORDER BY id LIMIT 4').fetchall()
     require(len(players)>=2,'Register at least two active players first')
     results=[]; lineup=[]
     for i,p in enumerate(players):
      winner=i==0
      awards=[{'id':r['id'],'name':r['name'],'points':r['points'],'frequency':achievement_type(r),'count':1 if r['id']=='play' else int(winner) if r['id']=='win' else 0} for r in s['scoring']]
      results.append({'player':p['id'],'winner':winner,'awards':awards,'total':sum(x['points']*x['count'] for x in awards)})
      lineup.append({'player':p['id'],'winner':winner,'commander':p['commander']})
     week=max(1,min(s['weeks'],c.execute('SELECT MAX(week) FROM (SELECT week FROM games UNION ALL SELECT week FROM upgrades)').fetchone()[0] or 1))
     gid=c.execute('INSERT INTO games(week,date,notes,results) VALUES(?,?,?,?)',(week,date.today().isoformat(),'SAMPLE GAME — test scoring only. Delete when finished.',json.dumps(results))).lastrowid
     meta={'source':'Sample','title':'Sample game — scoring test','players':lineup,'draw':False,'turns':10,'duration':60,'bracket':2}
     c.execute('INSERT INTO game_imports VALUES(?,?,?)',('sample:league-test',gid,json.dumps(meta)))
     c.commit(); return self.reply(200,{'ok':True,'game_id':gid})
    elif p=='/api/game':
     week=integer(d['week'],1,s['weeks']); rows=d['results']; require(2<=len(rows)<=4,'Choose 2–4 active players'); ids=set(); rules={r['id']:r for r in s['scoring']}; results=[]
     for r in rows:
      pid=integer(r['player'],1,10**9); require(pid not in ids and c.execute('SELECT 1 FROM players WHERE id=? AND active=1',(pid,)).fetchone(),'Invalid or duplicate player'); ids.add(pid); awards=[]
      for rid,count in r['counts'].items():
       require(rid in rules,'Unknown score rule'); rule=rules[rid]; integer(count,0,1 if achievement_type(rule)=='once' else 100); awards.append({'name':rule['name'],'count':count,'points':rule['points'],'id':rid,'frequency':achievement_type(rule)})
      results.append({'player':pid,'awards':awards,'total':sum(award_total(a) for a in awards)})
     require(sum(a['count'] for r in results for a in r['awards'] if a['id']=='win')<=1,'Only one winner per game'); c.execute('INSERT INTO games(week,date,notes,results) VALUES(?,?,?,?)',(week,string(d['date'],20),string(d.get('notes',''),2000),json.dumps(results)))
    elif p=='/api/game-awards':
     gid=integer(d['id'],1,10**9)
     record=c.execute('SELECT results FROM games WHERE id=?',(gid,)).fetchone(); require(record,'Unknown game')
     results=json.loads(record['results'])
     if 'achievement_counts' in d:
      apply_achievement_counts(results,s['scoring'],d['achievement_counts'])
      c.execute('UPDATE games SET results=? WHERE id=?',(json.dumps(results),gid))
      c.commit(); return self.reply(200,{'ok':True})
     if 'distribution' in d:
      apply_point_distribution(results,s['scoring'],d['distribution'])
      c.execute('UPDATE games SET results=? WHERE id=?',(json.dumps(results),gid))
      c.commit(); return self.reply(200,{'ok':True})
     updates=d['counts']; require(isinstance(updates,dict),'Invalid awards')
     for row in results:
      counts=updates.get(str(row['player']),{})
      require(isinstance(counts,dict),'Invalid player awards')
      existing={a['id'] for a in row['awards']}
      for rule in s['scoring']:
       rid=rule['id']
       if rid not in existing and rid not in ('play','win','__manual_points') and counts.get(rid,0)!=0:
        row['awards'].append({'id':rid,'name':rule['name'],'points':rule['points'],'count':0})
      if '__manual_points' in counts and '__manual_points' not in existing:
       row['awards'].append({'id':'__manual_points','name':'Manual points adjustment','points':1,'count':0})
      for a in row['awards']:
       if a['id'] not in ('play','win') and a['id'] in counts:
        a['count']=integer(counts[a['id']],-1000 if a['id']=='__manual_points' else 0,1000 if a['id']=='__manual_points' else 100)
        a.pop('awarded_points',None)
      row['total']=sum(award_total(a) for a in row['awards'])
     c.execute('UPDATE games SET results=? WHERE id=?',(json.dumps(results),gid))
    elif p=='/api/upgrade':
     pid=integer(d['player'],1,10**9); week=integer(d['week'],1,s['weeks']); cost=integer(d['cost'],0,1000000); added=string(d['added'],200); removed=string(d['removed'],200); require(added and removed,'Both cards required'); require(c.execute('SELECT 1 FROM players WHERE id=? AND active=1',(pid,)).fetchone(),'Unknown or inactive player')
     recorded=c.execute('SELECT week,cost FROM upgrades WHERE player=?',(pid,)).fetchall()
     validate_upgrade_allowance(s,week,cost,recorded)
     c.execute('INSERT INTO upgrades(player,week,added,removed,cost) VALUES(?,?,?,?,?)',(pid,week,added,removed,cost))
    elif p in ['/api/delete-game','/api/delete-upgrade']:
     table='games' if p.endswith('game') else 'upgrades'; c.execute('DELETE FROM '+table+' WHERE id=?',(integer(d['id'],1,10**9),))
    else: return self.reply(404,{'error':'Not found'})
    c.commit(); self.reply(200,{'ok':True})
  except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as e: self.reply(400,{'error':str(e)})
  except Exception as e:
   import traceback
   traceback.print_exc()
   self.reply(500,{'error':'Server error. Check PreconLeague container logs.'})
if __name__=='__main__': ThreadingHTTPServer(('0.0.0.0',PORT),Handler).serve_forever()
