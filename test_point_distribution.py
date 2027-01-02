import os, tempfile, unittest
os.environ.setdefault("ADMIN_PASSWORD","test-password")
_tmp=tempfile.TemporaryDirectory()
os.environ["DB_PATH"]=_tmp.name+"/league.db"
from app import apply_point_distribution, award_total
class DistributionTests(unittest.TestCase):
 def test_exact_points_and_recorded_result(self):
  rows=[{"player":1,"winner":True,"awards":[{"id":"win","name":"Win","points":3,"count":1}],"total":3},{"player":2,"winner":False,"awards":[{"id":"win","name":"Win","points":3,"count":0}],"total":0}]
  rules=[{"id":"win","name":"Win","points":3},{"id":"bonus","name":"Bonus","points":2}]
  apply_point_distribution(rows,rules,{"1":{"win":0,"bonus":5},"2":{"win":2,"bonus":-1}})
  self.assertEqual([row["total"] for row in rows],[5,1])
  self.assertEqual([row["winner"] for row in rows],[True,False])
  self.assertEqual([row["awards"][0]["count"] for row in rows],[1,0])
