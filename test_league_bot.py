import json
import unittest
from unittest.mock import patch, MagicMock
from league_bot import create_table, LeagueError

class CreateTests(unittest.TestCase):
    @patch("league_bot.build_opener")
    def test_private_table(self, opener):
        response=opener.return_value.open.return_value.__enter__.return_value
        response.status=201
        response.read.return_value=json.dumps({"id":"test","url":"https://www.convoke.games/en/play/test"}).encode()
        self.assertEqual(create_table(3,"test-key"),("test","https://www.convoke.games/en/play/test"))
        req=opener.return_value.open.call_args.args[0]
        self.assertEqual(json.loads(req.data),{"name":"Precon League – Week 3","isPublic":False,"seatLimit":4})
        self.assertEqual(req.get_header("X-api-key"),"test-key")
        self.assertEqual(opener.return_value.open.call_count,1)
    @patch("league_bot.build_opener")
    def test_reject_unexpected_host(self, opener):
        response=opener.return_value.open.return_value.__enter__.return_value
        response.status=201
        response.read.return_value=b'{"id":"test","url":"https://example.com/play/test"}'
        with self.assertRaises(LeagueError):
            create_table(1,"test-key")
