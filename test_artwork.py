import os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
tmp=tempfile.TemporaryDirectory()
os.environ['DB_PATH']=str(Path(tmp.name)/'league.db')
os.environ['ADMIN_PASSWORD']='test-only'
import app
URL='https://cards.scryfall.io/art_crop/front/a/b/ab123456-1234-4321-abcd-123456789abc.jpg?1700000000'
class ArtworkTests(unittest.TestCase):
 def test_validation(self):
  self.assertTrue(app.valid_art_url(URL))
  self.assertFalse(app.valid_art_url(URL.replace('cards.scryfall.io','example.com')))
  self.assertFalse(app.valid_art_url(URL.replace('.jpg','.png')))
 def test_download_and_reuse(self):
  jpeg=bytes.fromhex('ffd8ffe000104a4649460001ffd9')
  response=MagicMock()
  response.headers.get_content_type.return_value='image/jpeg'
  response.read.return_value=jpeg
  opener=MagicMock()
  opener.open.return_value.__enter__.return_value=response
  with patch.object(app,'build_opener',return_value=opener):
   url=app.local_art(URL)
   self.assertTrue(url.startswith('/art/'))
   self.assertEqual((app.ART_CACHE/Path(url).name).read_bytes(),jpeg)
   self.assertEqual(app.local_art(URL),url)
   self.assertEqual(opener.open.call_count,1)
if __name__=='__main__': unittest.main()
