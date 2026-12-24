import tempfile
from datetime import timedelta

from cloudinary_storage.storage import RawMediaCloudinaryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Book, FocusTrack, Subscription, User, get_focus_storage

FAKE_MP3 = b'ID3\x03\x00\x00\x00\x00\x00\x00' + b'\x00' * 128


class FocusMusicTests(TestCase):
    def setUp(self):
        self.tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_media.cleanup)
        override = override_settings(MEDIA_ROOT=self.tmp_media.name)
        override.enable()
        self.addCleanup(override.disable)

        self.staff = User.objects.create_user(
            username='fm_staff', email='fm_staff@example.com', full_name='Staff',
            password='password123', is_approved=True, is_staff=True,
        )
        self.prem = User.objects.create_user(
            username='fm_prem', email='fm_prem@example.com', full_name='Prem',
            password='password123', is_approved=True,
        )
        Subscription.objects.update_or_create(
            user=self.prem,
            defaults={'is_premium': True, 'end_date': timezone.now() + timedelta(days=10)},
        )
        self.reg = User.objects.create_user(
            username='fm_reg', email='fm_reg@example.com', full_name='Reg',
            password='password123', is_approved=True,
        )
        self.exp = User.objects.create_user(
            username='fm_exp', email='fm_exp@example.com', full_name='Exp',
            password='password123', is_approved=True,
        )
        Subscription.objects.update_or_create(
            user=self.exp,
            defaults={'is_premium': True, 'end_date': timezone.now() - timedelta(days=1)},
        )
        self.ebook = Book.objects.create(
            google_books_id='fm-test-ebook',
            title='Focus Test Book',
            authors='Test Author',
            is_premium_ebook=True,
            ebook_file=SimpleUploadedFile('test.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
        )

    def test_production_uses_raw_cloudinary_storage(self):
        with override_settings(DEBUG=False):
            self.assertIsInstance(get_focus_storage(), RawMediaCloudinaryStorage)

    def test_upload_validation_and_permissions(self):
        self.client.force_login(self.staff)
        self.client.post('/admin-panel/focus/add/', {
            'name': 'Bad Ext',
            'audio': SimpleUploadedFile('song.wav', FAKE_MP3, content_type='audio/wav'),
        })
        self.client.post('/admin-panel/focus/add/', {
            'name': 'Bad Header',
            'audio': SimpleUploadedFile('fake.mp3', b'NOTANMP3DATA', content_type='audio/mpeg'),
        })
        self.assertEqual(FocusTrack.objects.count(), 0)

        self.client.post('/admin-panel/focus/add/', {
            'name': 'Rainy Study',
            'audio': SimpleUploadedFile('rain.mp3', FAKE_MP3, content_type='audio/mpeg'),
        })
        track = FocusTrack.objects.get(name='Rainy Study')

        adm = self.client.get('/admin-panel/').content.decode()
        self.assertIn('Focus Music', adm)
        self.assertIn('Rainy Study', adm)

        # Staff and active Premium can list and stream MP3
        track_url = None
        for u in (self.staff, self.prem):
            self.client.force_login(u)
            res = self.client.get('/focus/tracks/')
            self.assertEqual(res.status_code, 200)
            tracks = res.json()['tracks']
            self.assertEqual(len(tracks), 1)
            track_url = tracks[0]['url']
            self.assertTrue(track_url.startswith('/media/focus/'))
            aud = self.client.get(track_url)
            self.assertEqual(aud.status_code, 200)
            self.assertEqual(aud['Content-Type'], 'audio/mpeg')
            body = b''.join(aud.streaming_content)
            aud.close()
            self.assertEqual(body, FAKE_MP3)

        # Regular and expired users get 403 and cannot upload/delete
        for u in (self.reg, self.exp):
            self.client.force_login(u)
            self.assertEqual(self.client.get('/focus/tracks/').status_code, 403)
            self.assertEqual(self.client.get(track_url).status_code, 403)
            self.client.post('/admin-panel/focus/add/', {
                'name': 'Sneaky',
                'audio': SimpleUploadedFile('s.mp3', FAKE_MP3, content_type='audio/mpeg'),
            })
            self.client.post(f'/admin-panel/focus/delete/{track.id}/')
        self.assertEqual(FocusTrack.objects.count(), 1)

        # Reader and Listen show Focus sound menu above main content + ducking hook
        self.client.force_login(self.prem)
        reader_html = self.client.get(f'/read/{self.ebook.id}/').content.decode()
        self.assertLess(reader_html.index('id="focus-track"'), reader_html.index('id="pdf-canvas"'))
        listen_html = self.client.get(f'/listen/{self.ebook.id}/').content.decode()
        self.assertLess(listen_html.index('id="focus-track"'), listen_html.index('id="transcript"'))
        self.assertIn('rwMusicDuck(playing)', listen_html)

        # Path traversal blocked
        self.assertIn(self.client.get('/media/focus/..%2Fsecret.mp3').status_code, (400, 404))

        # Staff delete removes track
        self.client.force_login(self.staff)
        self.client.post(f'/admin-panel/focus/delete/{track.id}/')
        self.assertFalse(FocusTrack.objects.filter(id=track.id).exists())

        # MP3 with leading zero padding bytes before MPEG sync frame is accepted
        padded_mp3 = b'\x00' * 128 + b'\xff\xfb\x90\x00' + b'\x00' * 64
        self.client.post('/admin-panel/focus/add/', {
            'name': 'Padded Rain',
            'audio': SimpleUploadedFile('padded.mp3', padded_mp3, content_type='audio/mpeg'),
        })
        self.assertTrue(FocusTrack.objects.filter(name='Padded Rain').exists())

        # Renamed M4A and oversized MP3 return specific error messages
        res_m4a = self.client.post('/admin-panel/focus/add/', {
            'name': 'Fake M4A',
            'audio': SimpleUploadedFile('fake.mp3', b'\x00\x00\x00\x18ftypM4A ', content_type='audio/mpeg'),
        }, follow=True)
        self.assertContains(res_m4a, 'M4A/MP4 file renamed to .mp3')

        oversized = SimpleUploadedFile('big.mp3', FAKE_MP3 + b'\x00' * (10 * 1024 * 1024), content_type='audio/mpeg')
        res_big = self.client.post('/admin-panel/focus/add/', {
            'name': 'Too Big',
            'audio': oversized,
        }, follow=True)
        self.assertContains(res_big, 'File is too large')
