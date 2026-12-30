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

class ReserveTests(unittest.TestCase):
    def test_only_initiator_linked(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from league_bot import reserve_game
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "league.db")
            with sqlite3.connect(db) as c:
                c.executescript("""
                CREATE TABLE players(id INTEGER PRIMARY KEY,name TEXT,active INTEGER);
                CREATE TABLE discord_profiles(player_id INTEGER,discord_id TEXT);
                CREATE TABLE settings(id INTEGER,data TEXT);
                CREATE TABLE games(week INTEGER);
                CREATE TABLE upgrades(week INTEGER);
                INSERT INTO players VALUES (1,'One',1),(2,'Two',1),(3,'Three',1),(4,'Four',1);
                INSERT INTO discord_profiles VALUES (1,'123456789012345678');
                INSERT INTO settings VALUES (1,'{"weeks":8}');
                """)
            with patch("league_bot.DB",db):
                self.assertEqual(reserve_game("123456789012345678",3,"100"),(3,["123456789012345678"]))
                with self.assertRaises(LeagueError):
                    reserve_game("999999999999999999",3,"101")
