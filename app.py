import os
import random
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify, send_file
import requests
import pandas as pd
from dotenv import load_dotenv
import io
import time
import urllib.parse

# Load API Keys dari file .env
load_dotenv()

app = Flask(__name__)

# ========== API KEY ROTATOR ==========
class YouTubeAPIKeyRotator:
    def __init__(self):
        self.api_keys = []
        self.current_index = 0
        self.key_status = {}
        self.load_keys()
    
    def load_keys(self):
        """Load semua API Key dari environment variable"""
        for i in range(1, 10):
            key = os.getenv(f'YOUTUBE_API_KEY_{i}')
            if key and key.strip():
                self.api_keys.append(key.strip())
                self.key_status[key] = {
                    'is_active': True,
                    'error_count': 0,
                    'last_used': None
                }
        
        random.shuffle(self.api_keys)
        print(f"✅ Berhasil memuat {len(self.api_keys)} API Key")
    
    def get_next_key(self):
        """Ambil API Key berikutnya"""
        if not self.api_keys:
            return None
        
        key = self.api_keys[self.current_index]
        self.current_index = (self.current_index + 1) % len(self.api_keys)
        return key
    
    def mark_key_error(self, key):
        """Tandai key error"""
        if key in self.key_status:
            self.key_status[key]['error_count'] += 1
            if self.key_status[key]['error_count'] >= 3:
                self.key_status[key]['is_active'] = False
                print(f"⚠️  API Key {key[:10]}... dinonaktifkan")
    
    def get_active_keys(self):
        """Dapatkan key yang aktif"""
        return [k for k in self.api_keys if self.key_status.get(k, {}).get('is_active', False)]

key_rotator = YouTubeAPIKeyRotator()
YOUTUBE_API_URL = "https://www.googleapis.com/youtube/v3"

def make_youtube_request(endpoint, params, user_api_key=None, max_retries=3):
    """Request ke YouTube API dengan prioritas custom_api_key atau auto ganti key server."""
    params = params.copy()
    
    for attempt in range(max_retries):
        api_key = user_api_key if user_api_key and attempt == 0 else key_rotator.get_next_key()
        
        if not api_key:
            return {'error': 'Tidak ada API Key yang valid tersedia'}
        
        params['key'] = api_key
        
        try:
            response = requests.get(f"{YOUTUBE_API_URL}/{endpoint}", params=params, timeout=10)
            
            if response.status_code in [403, 429]:
                key_rotator.mark_key_error(api_key)
                time.sleep(1)
                continue
            
            if response.status_code == 200:
                return response.json()
            
            return {'error': f"Error {response.status_code}"}
            
        except Exception as e:
            if attempt == max_retries - 1:
                return {'error': str(e)}
            time.sleep(2)
    
    return {'error': 'Gagal setelah beberapa percobaan'}

def calculate_hours_since_upload(upload_date):
    upload_datetime = datetime.strptime(upload_date, '%Y-%m-%dT%H:%M:%SZ')
    now = datetime.utcnow()
    delta = now - upload_datetime
    return max(delta.total_seconds() / 3600, 1)

def format_duration(duration):
    duration = duration.replace('PT', '')
    hours = minutes = seconds = 0
    
    if 'H' in duration:
        hours_part = duration.split('H')[0]
        hours = int(hours_part)
        duration = duration.split('H')[1]
    
    if 'M' in duration:
        minutes_part = duration.split('M')[0]
        minutes = int(minutes_part)
        duration = duration.split('M')[1]
    
    if 'S' in duration:
        seconds_part = duration.replace('S', '')
        seconds = int(seconds_part)
    
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"

def format_number(num):
    if num >= 1000000:
        return f"{num/1000000:.1f}M"
    elif num >= 1000:
        return f"{num/1000:.1f}K"
    return str(num)

def search_videos(keyword, region='KR', period='today', duration='any', user_api_key=None):
    now = datetime.utcnow()
    
    if period == 'today':
        published_after = (now - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    elif period == 'week':
        published_after = (now - timedelta(days=7)).strftime('%Y-%m-%dT%H:%M:%SZ')
    elif period == 'month':
        published_after = (now - timedelta(days=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
    else:
        published_after = None
    
    search_params = {
        'part': 'snippet',
        'q': keyword,
        'type': 'video',
        'regionCode': region,
        'maxResults': 50,
        'order': 'viewCount'
    }
    
    if duration != 'any':
        search_params['videoDuration'] = duration

    if published_after:
        search_params['publishedAfter'] = published_after
    
    search_data = make_youtube_request('search', search_params, user_api_key=user_api_key)
    
    if 'error' in search_data or 'items' not in search_data:
        return {'videos': [], 'error': search_data.get('error', 'No results')}
    
    video_ids = [item['id'].get('videoId') for item in search_data['items'] if item.get('id', {}).get('videoId')]
    channel_ids = list(set([item['snippet'].get('channelId') for item in search_data['items'] if item.get('snippet', {}).get('channelId')]))
    
    if not video_ids:
        return {'videos': [], 'error': 'No video IDs found in search results'}
    
    videos_params = {'part': 'statistics,contentDetails', 'id': ','.join(video_ids)}
    videos_data = make_youtube_request('videos', videos_params, user_api_key=user_api_key)
    
    channel_subs = {}
    
    # YouTube API /channels endpoint only accepts max 50 IDs per request
    # Split channel_ids into chunks of 50
    for i in range(0, len(channel_ids), 50):
        chunk = channel_ids[i:i+50]
        channels_params = {'part': 'statistics', 'id': ','.join(chunk)}
        channels_data = make_youtube_request('channels', channels_params, user_api_key=user_api_key)
        
        if 'items' in channels_data:
            for channel in channels_data['items']:
                subs = channel.get('statistics', {}).get('subscriberCount')
                channel_subs[channel['id']] = int(subs) if subs else 0
    
    videos = []
    if 'items' in videos_data:
        for item in videos_data['items']:
            snippet = next((s for s in search_data['items'] if s.get('id', {}).get('videoId') == item['id']), None)
            if not snippet:
                continue
            
            stats = item.get('statistics', {})
            duration = item.get('contentDetails', {}).get('duration', 'PT0S')
            upload_date = snippet['snippet']['publishedAt']
            hours_since = calculate_hours_since_upload(upload_date)
            views = int(stats.get('viewCount', 0))
            vph = int(views / hours_since) if hours_since > 0 else 0
            
            videos.append({
                'video_id': item['id'],
                'title': snippet['snippet']['title'],
                'channel_name': snippet['snippet']['channelTitle'],
                'channel_subs': channel_subs.get(snippet['snippet']['channelId'], 0),
                'upload_date': upload_date[:10],
                'duration': format_duration(duration),
                'views': views,
                'likes': int(stats.get('likeCount', 0)),
                'comments': int(stats.get('commentCount', 0)),
                'vph': vph,
                'formatted_views': format_number(views),
                'formatted_subs': format_number(channel_subs.get(snippet['snippet']['channelId'], 0)),
                'formatted_likes': format_number(int(stats.get('likeCount', 0))),
                'formatted_vph': format_number(vph)
            })
    
    return {'videos': videos}

@app.route('/')
def home():
    return render_template('home.html')

@app.route('/youtube-research')
def youtube_research():
    return render_template('index.html', 
                         active_keys=len(key_rotator.get_active_keys()),
                         total_keys=len(key_rotator.api_keys))

@app.route('/content-research')
def content_research():
    return "<h2>Halaman Riset Konten Sedang dalam Pengembangan...</h2><p><a href='/'>Kembali ke Home</a></p>"

@app.route('/search', methods=['POST'])
def search():
    keyword = request.form.get('keyword', '')
    region = request.form.get('region', 'KR')
    period = request.form.get('period', 'today')
    duration = request.form.get('duration', 'any')
    user_api_key = request.form.get('user_api_key', '').strip()
    
    if not keyword:
        return jsonify({'error': 'Masukkan keyword'})
    
    result = search_videos(keyword, region, period, duration, user_api_key)
    
    if 'error' in result:
        return jsonify({'error': result['error']})
    
    videos = result.get('videos', [])
    videos.sort(key=lambda x: x['views'], reverse=True)
    
    return jsonify({
        'videos': videos[:50],
        'total': len(videos),
        'keyword': keyword
    })

@app.route('/export', methods=['POST'])
def export_csv():
    data = request.get_json()
    videos = data.get('videos', [])
    
    if not videos:
        return jsonify({'error': 'Tidak ada data'})
    
    df_data = []
    for v in videos:
        url = f"https://www.youtube.com/watch?v={v.get('video_id', '')}"
        df_data.append({
            'Title': v['title'],
            'URL': url,
            'Channel': v['channel_name'],
            'Subscribers': v['channel_subs'],
            'Upload Date': v['upload_date'],
            'Duration': v['duration'],
            'Views': v['views'],
            'Likes': v['likes'],
            'Comments': v['comments'],
            'VPH': v['vph']
        })
    
    df = pd.DataFrame(df_data)
    output = io.BytesIO()
    df.to_csv(output, index=False, encoding='utf-8-sig')
    output.seek(0)
    
    return send_file(
        output,
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'youtube_export_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
    )

@app.route('/translate', methods=['POST'])
def translate_keyword():
    data = request.get_json()
    keyword = data.get('keyword', '').strip()
    region = data.get('region', 'US')
    
    if not keyword:
        return jsonify({'translated': ''})
    
    # Mapping region code to language code
    lang_map = {
        'KR': 'ko', 'JP': 'ja', 'ID': 'id', 'US': 'en', 'GB': 'en', 'AU': 'en', 'CA': 'en',
        'MY': 'ms', 'SG': 'en', 'TH': 'th', 'PH': 'tl', 'IN': 'hi', 'FR': 'fr', 'DE': 'de',
        'BR': 'pt', 'MX': 'es', 'TW': 'zh-TW'
    }
    
    target_lang = lang_map.get(region, 'en')
    
    if target_lang == 'id': # If target is Indonesian, no need to translate from Indonesian
        return jsonify({'translated': keyword})
        
    try:
        # Menggunakan MyMemory Translation API (Free, but basic)
        encoded_text = urllib.parse.quote(keyword)
        url = f"https://api.mymemory.translated.net/get?q={encoded_text}&langpair=id|{target_lang}"
        response = requests.get(url, timeout=5)
        
        if response.status_code == 200:
            result = response.json()
            translated_text = result.get('responseData', {}).get('translatedText', keyword)
            # Kadang MyMemory error return string berisi "MEMORY" jika quota habis dll.
            if "MYMEMORY WARNING" in translated_text:
                return jsonify({'translated': keyword, 'error': 'API Limit Terjemahan'})
            return jsonify({'translated': translated_text})
            
    except Exception as e:
        print("Translate Error:", str(e))
        
    return jsonify({'translated': keyword, 'error': 'Gagal koneksi terjemahan'})

@app.route('/status')
def status():
    return jsonify({
        'active_keys': len(key_rotator.get_active_keys()),
        'total_keys': len(key_rotator.api_keys)
    })

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)