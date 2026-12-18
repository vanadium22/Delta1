from statistics import stdev
from unittest import TestCase
from unittest.mock import Mock

from ..lab.performance import draw, overview, is_winner


def sample(start,end,nav):
    return dict(日期=[start,end],净值=nav,交易日=len(nav),收益=nav[-1]-1,夏普=None,回撤=0.)


class Performance(TestCase):
    def test_combination(self):
        t = dict(编号=2,轮次=1,训练=sample("01","02",[1.1,1.1]),验证=sample("03","04",[.9,.99]))
        s = dict(试验=[t],锁定编号=1,留出=sample("05","06",[2,3]),压力=sample("05","06",[3,4]))
        cards,paths = overview(s,t)
        m = cards[0]
        self.assertEqual(cards[3],{})
        self.assertEqual(paths[2],[])
        self.assertEqual(m["交易日"],4)
        self.assertEqual(m["日期"],["01","04"])
        self.assertAlmostEqual(m["收益"],.089)
        self.assertAlmostEqual(m["回撤"],.1)
        self.assertAlmostEqual(m["夏普"],.025/stdev([.1,0,-.1,.1])*252**.5)
        self.assertAlmostEqual(m["年化收益"],1.089**63-1)
        s["锁定编号"] = 2
        cards,paths = overview(s,t)
        self.assertAlmostEqual(cards[0]["收益"],1.089*3-1)
        self.assertEqual(cards[0]["交易日"],6)
        self.assertEqual(paths[2][0],paths[1][-1])
        canvas = Mock()
        canvas.winfo_width.return_value = 840
        canvas.winfo_height.return_value = 325
        draw(canvas,s,t)
        self.assertEqual(canvas.create_oval.call_count,3)

    def test_legacy_and_missing(self):
        t = dict(轮次=1,训练=sample("01","02",[1.,1.]))
        s = dict(试验=[t],锁定轮次=1)
        self.assertTrue(is_winner(s,t))
        s["试验"].append(dict(轮次=1))
        self.assertFalse(is_winner(s,t))
        cards,_ = overview(s,t)
        self.assertIsNone(cards[0]["夏普"])
        self.assertEqual(cards[0]["收益"],0)
        self.assertFalse(overview(s,{})[0][0])
        del t["训练"]["净值"]
        self.assertFalse(overview(s,t)[0][0])
