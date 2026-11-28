import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from read_frames import source_moments


def save(path, rows, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    if source == 'courtsketch':
        data = {'t': [t for t, _ in rows], 'players': {'123': [v for _,v in rows]},
                'ball': [[10, 20] for _ in rows]}
        with zipfile.ZipFile(path, 'w') as game:
            game.writestr('frames/1-100.json', json.dumps(data))
    else:
        data = {'frames': [{'t': t, 'f': {'123': v, 'ball': [10, 20]}} for t,v in rows]}
        with gzip.open(path, 'wt', encoding='utf-8') as out:
            out.write(json.dumps({'response': data})+'\n')


class ReadNightly(unittest.TestCase):
    def test_sources_with_and_without_full_archive(self):
        game_id = '0022600052'
        for source, directory, suffix in [('hoopology','hoopology','.windows.jsonl.gz'),
                                         ('courtsketch','games','.zip')]:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as folder:
                season = Path(folder)
                quarter = season / (source+'-periods') / game_id / ('Q2'+suffix)
                save(quarter, [(7,[3,4]), (9,[5,6]), (12,[7,8])], source)
                self.assertEqual([r[0] for r in source_moments(season,game_id,source)], [7,9,12])
                save(season/directory/(game_id+suffix), [(4,[1,2]),(7,None),(9,[7,7]),(16,[2,2])], source)
                combined = list(source_moments(season,game_id,source))
                self.assertEqual([(r[0],r[2]['123']) for r in combined],
                                 [(4,[1,2]),(7,[3,4]),(9,[7,7]),(12,[7,8]),(16,[2,2])])


if __name__ == '__main__':
    unittest.main()
