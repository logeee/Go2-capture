import hashlib,io,json,struct,tempfile,unittest,zipfile
from pathlib import Path
from prepare_delivery import prepare,file_hashes

class DeliveryTest(unittest.TestCase):
    def test_preview_package_preserves_input_and_labels_derivation(self):
        try:from PIL import Image
        except ImportError:self.skipTest('Pillow is required for optional pseudocolor delivery test')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'session';source.mkdir()
            (source/'manifest.json').write_text(json.dumps({'state':'stopped','label':'test','task':{'site':'lab'}}))
            payload=bytearray();rows=[]
            for i,kind in enumerate(('video','points','video')):
                if kind=='video':
                    image=Image.new('RGB',(160,96),(110+i*20,140,170));buffer=io.BytesIO();image.save(buffer,format='JPEG');body=buffer.getvalue()
                else:body=struct.pack('<fff',1,2,3)
                rows.append(dict(record_id=i,kind=kind,offset=len(payload),length=len(body),received_monotonic_ns=(i+1)*100000000,payload_sha256=hashlib.sha256(body).hexdigest()))
                payload.extend(body)
            (source/'segment-00000.bin').write_bytes(payload)
            (source/'segment-00000.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
            before=file_hashes(source);result=prepare(source,root/'delivered',True)
            self.assertEqual(file_hashes(source),before);self.assertEqual(file_hashes(root/'delivered/source_records'),before)
            self.assertEqual(result['videos']['original_preview']['frames'],2)
            self.assertFalse(result['videos']['original_preview']['jpeg_payloads_reencoded'])
            self.assertTrue(result['videos']['simulated_pseudocolor']['simulated'])
            self.assertFalse(result['videos']['simulated_pseudocolor']['temperature_measurement'])
            with zipfile.ZipFile(root/'delivered.zip') as archive:self.assertIsNone(archive.testzip())
            self.assertIn('非热红外',(root/'delivered/回看.html').read_text(encoding='utf-8'))
            ply=next((root/'delivered/frames/point_preview').glob('*.ply')).read_bytes()
            self.assertTrue(ply.endswith(struct.pack('<fff',1,2,3)))
            with self.assertRaises(ValueError):prepare(source,source/'bad')
            (source/'segment-00000.bin').write_bytes(b'CORRUPT'+payload[7:])
            with self.assertRaises(ValueError):prepare(source,root/'corrupt')

if __name__=='__main__':unittest.main()
