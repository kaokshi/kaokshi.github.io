import io
import unittest
import zipfile
from xml.sax.saxutils import escape
from src.zen_dzen_xlsx import HEADERS, CHANNELS, import_report

def fixture(channel="science", duplicate=False, wrong_total=False, extra=None, start="2026-11-25", end="2026-11-25", all_only=False, empty=False):
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Статистика" r:id="r1"/>'+('' if all_only else '<sheet name="Дзен" r:id="r2"/>')+''+(f'<sheet name="{extra}" r:id="r3"/>' if extra else '')+'</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/><Relationship Id="r2" Target="worksheets/sheet2.xml"/>'+('<Relationship Id="r3" Target="worksheets/sheet3.xml"/>' if extra else '')+'</Relationships>')
        if extra: z.writestr("xl/worksheets/sheet3.xml", '<worksheet><sheetData><row><c r="Z99" t="inlineStr"><is><t>not parsed</t></is></c></row></sheetData></worksheet>')
        for i, n in ((1,12),(2,9)):
            if all_only and i == 2: continue
            plat="Все платформы" if i==1 else "Дзен"
            total=["Всего",plat,None,None,None,10,2,1,3,0,4,1][:n]
            row=[46349.2,plat,"Статья","Synthetic fixture","https://dzen.ru/media/id/"+"a"*24+"/"+"b"*24,10,2,1,3,0,0,1][:n]
            table={1:['Публикации канала "'+CHANNELS[channel]+'", по времени события, период '+start+' - '+end],3:HEADERS[:n],4:total,5:row}
            if empty: del table[5]
            if duplicate: table[6]=row
            xml='<worksheet><sheetData>'
            for r, vals in table.items():
                xml+='<row>'
                for c,v in enumerate(vals):
                    if v is None: continue
                    ref=chr(65+c)+str(r)
                    xml+=f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>' if isinstance(v,str) else f'<c r="{ref}"><v>{v}</v></c>'
                xml+='</row>'
            z.writestr(f"xl/worksheets/sheet{i}.xml",xml+'</sheetData></worksheet>')
    return out.getvalue()

class ImportTest(unittest.TestCase):
    def test_no_metrics_can_be_taken_from_an_empty_report(self):
        from src.zen_dzen_sync_import import compact_report
        data = fixture(all_only=True, empty=True)
        self.assertEqual(compact_report(data, "science", "a"*24),
                         dict(channel="science", start="2026-11-25", end="2026-11-25", empty=True))
        with self.assertRaises(ValueError):
            compact_report(data, "cinema", "a"*24)

    def test_daily_aggregate_without_platform(self):
        from src.zen_dzen_sync_import import compact_report
        data = fixture(all_only=True)
        with self.assertRaisesRegex(ValueError, "missing_sheet"):
            import_report(data, "science", "a"*24)
        with self.assertRaisesRegex(ValueError, "channel_binding_mismatch"):
            compact_report(data, "science", "c"*24)
        row = compact_report(data, "science", "a"*24)
        self.assertIsNone(row["dzen"])
        self.assertEqual(row["all"]["impressions"], 10)


    def test_all_channels_and_separate_totals(self):
        for c in CHANNELS:
            r=import_report(fixture(c),c)
            self.assertEqual(r["all_platforms"]["totals"]["impressions"],10)
            self.assertEqual(r["dzen_platform"]["totals"]["impressions"],10)
            self.assertEqual(r["all_platforms"]["total_minus_publication_sum"]["subscriptions"],4)
            self.assertEqual(r["all_platforms"]["publication_count"],1)
            self.assertIsNone(r["ctr"])
            self.assertIsNone(r["revenue"])
    def test_a_longer_report_window_is_refused(self):
        # The owner sees the daily figure. A workbook printed for a longer
        # window must not be accepted as the daily one.
        with self.assertRaisesRegex(ValueError, "unexpected_report_period"):
            import_report(fixture(start="2026-08-29", end="2026-11-26"), "science")
        with self.assertRaisesRegex(ValueError, "unexpected_report_period"):
            import_report(fixture(start="2026-11-25", end="2026-11-26"), "science")
        # The exact window the owner asked for is accepted.
        report = import_report(fixture(), "science", period_days=1)
        self.assertEqual(report["all_platforms"]["start"], "2026-11-25")
        self.assertEqual(report["all_platforms"]["end"], "2026-11-25")
        # A longer window can still be requested explicitly.
        longer = import_report(fixture(start="2026-11-01", end="2026-11-25"),
                               "science", period_days=25)
        self.assertEqual(longer["all_platforms"]["start"], "2026-11-01")

    def test_replay(self):
        self.assertEqual(import_report(fixture(),"science")["snapshot_id"],import_report(fixture(),"science")["snapshot_id"])
    def test_binding(self):
        self.assertEqual(import_report(fixture(),"science","a"*24)["channel_binding"],"expected_id_matched")
        with self.assertRaises(ValueError): import_report(fixture(),"science","c"*24)
        with self.assertRaises(ValueError): import_report(fixture(),"cinema")
    def test_duplicate_rejected(self):
        with self.assertRaises(ValueError): import_report(fixture(duplicate=True),"science")

    def test_extra_platform_sheet_is_skipped_without_changing_totals(self):
        # Dzen now adds per-platform sheets such as "Mail.ru"; the verified totals stay
        # the two known sheets and the extra sheet is not parsed (even if malformed).
        base=import_report(fixture(),"science","a"*24)
        withextra=import_report(fixture(extra="Mail.ru"),"science","a"*24)
        self.assertEqual(withextra["all_platforms"]["totals"],base["all_platforms"]["totals"])
        self.assertEqual(withextra["dzen_platform"]["totals"],base["dzen_platform"]["totals"])
        self.assertEqual(withextra["channel_binding"],"expected_id_matched")
    def test_missing_main_sheet_still_rejected(self):
        broken=fixture(extra="Mail.ru").replace('name="Дзен"'.encode(), 'name="Xзен"'.encode())
        with self.assertRaises(ValueError): import_report(broken,"science")
