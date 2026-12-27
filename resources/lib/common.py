# -*- coding: utf-8 -*-

from __future__ import unicode_literals

from base64 import b64decode
from calendar import timegm
from datetime import date, datetime, timedelta
from hashlib import md5
from inputstreamhelper import Helper
from json import dump, load, loads
from os.path import join
from platform import uname
from string import capwords
from time import mktime, sleep, strptime, time
from urllib.parse import urlencode
from uuid import UUID

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

# Cache for the parsed json cache files, and for the labels resolved out of
# the resource strings. The resource strings alone are a single file of ~2 mb
# with ~18k entries, and reading and parsing it once per label made building
# a directory take seconds.
# These live on module level on purpose: addon.xml sets reuselanguageinvoker,
# so they survive between plugin invocations and a page only pays for the
# parse once per kodi session. Entries are keyed on the modification time of
# their file and dropped whenever it is re-read or rewritten, so a language
# switch still takes effect.
_file_cache = {}
_resource_cache = {}

# How long a cached copy of the resource strings is used before it is
# fetched again.
RESOURCES_MAX_AGE = 7 * 24 * 3600

FIREFOX_VERSION = '160.0'
DEFAULT_UA_PLATFORM = 'smarttv'
DEFAULT_UA_BROWSER = 'tizen'

# Browser part of the user agent, keyed on the 'ua_browser' setting. The
# system part is picked by the 'ua_platform' setting in get_user_agent().
USER_AGENT_BROWSERS = {
    'tizen': 'AppleWebKit/537.36 (KHTML, like Gecko) 130.0.6723.116/10.0 TV Safari/537.36',
    'chrome': 'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36',
    'edge': 'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36 Edg/157.0.0.0',
    'firefox': f'Gecko/20100101 Firefox/{FIREFOX_VERSION}',
    'safari': 'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.0 Safari/605.1.15'
}

# 'sec-ch-ua' per browser. Only chromium based browsers send client hints,
# firefox and safari do not. The versions have to match the user agent.
USER_AGENT_CLIENT_HINTS = {
    'tizen': '"Chromium";v="130", "Not-A.Brand";v="99"',
    'chrome': '"Chromium";v="157", "Google Chrome";v="157", "Not-A.Brand";v="99"',
    'edge': '"Chromium";v="157", "Microsoft Edge";v="157", "Not-A.Brand";v="99"'
}

# Browsers that exist on a platform, the first one is the fallback if the
# selected browser is not available there.
USER_AGENT_PLATFORM_BROWSERS = {
    'smarttv': ['tizen'],
    'android': ['chrome', 'edge', 'firefox'],
    'chromeos': ['chrome', 'edge', 'firefox'],
    'linux': ['chrome', 'edge', 'firefox'],
    'macos': ['safari', 'chrome', 'edge', 'firefox'],
    'windows': ['firefox', 'chrome', 'edge']
}

# 'sec-ch-ua-platform' per platform
USER_AGENT_CLIENT_HINT_PLATFORMS = {
    'smarttv': 'Linux',
    'android': 'Android',
    'chromeos': 'Chrome OS',
    'linux': 'Linux',
    'macos': 'macOS',
    'windows': 'Windows'
}

# Service dictionary names of the API endpoints, the key is the setting that
# holds the selected url. The urls on offer are cached in 'api_versions_*'.
API_ENDPOINTS = {
    'api_endpoint_rail': 'Rail',
    'api_endpoint_rails': 'Rails',
    'api_endpoint_epg': 'EpgWithDateRange',
    'api_endpoint_event': 'Event',
    'api_endpoint_playback': 'Playback',
    'api_endpoint_signin': 'SignIn',
    'api_endpoint_signout': 'SignOut',
    'api_endpoint_refresh_access_token': 'RefreshAccessToken',
    'api_endpoint_userprofile': 'UserProfile',
    'api_endpoint_resource_strings': 'ResourceStrings',
    'api_endpoint_devices': 'Devices',
    'api_endpoint_search': 'SearchV2'
}


class Common():


    def __init__(self, addon=None, addon_handle=None, addon_url=None):
        self.api_base = 'https://www.dazn.com/'
        self.api_img_base = 'https://image.discovery.indazn.com/eu/v3/eu/none'
        self.time_format = '%Y-%m-%dT%H:%M:%SZ'
        self.date_format = '%Y-%m-%d'
        self.portability_list = ['AT', 'DE', 'IT', 'ES']

        self.addon = addon
        self.addon_handle = addon_handle
        self.addon_url = addon_url
        self.addon_id = self.addon.getAddonInfo('id')
        self.addon_name = self.addon.getAddonInfo('name')
        self.addon_version = self.addon.getAddonInfo('version')
        self.addon_icon = self.addon.getAddonInfo('icon')
        self.addon_fanart = self.addon.getAddonInfo('fanart')
        self.content = self.addon.getSetting('content')
        self.view_id = self.addon.getSetting('view_id')
        self.view_id_videos = self.addon.getSetting('view_id_videos')
        self.view_id_epg = self.addon.getSetting('view_id_epg')
        self.force_view = self.addon.getSetting('force_view') == 'true'
        self.hide_total_playtime = self.addon.getSetting('hide_total_playtime') == 'true'
        self.cache_directories = self.addon.getSetting('cache_directories') == 'true'
        self.entitlements = None
        self.only_playable = None
        self.startup = self.addon.getSetting('startup') == 'true'
        self.select_cdn = self.addon.getSetting('select_cdn') == 'true'
        self.preferred_cdn = self.addon.getSetting('preferred_cdn')
        self.max_bw = self.addon.getSetting('max_bw')
        self.resources = self.addon.getSetting('api_endpoint_resource_strings')
        self.resources_checked = False
        self.rail_cache = 'rails.json'
        self.kodi_version = int(xbmc.getInfoLabel('System.BuildVersion').split('.')[0])
        self.ua_platform = self.addon.getSetting('ua_platform') or DEFAULT_UA_PLATFORM
        # The browser list shown in the settings depends on the platform, macos
        # (and auto, which may resolve to it) offers safari additionally.
        if self.ua_platform in ('macos', 'auto'):
            ua_browser_setting = 'ua_browser_macos'
        elif self.ua_platform == 'windows':
            ua_browser_setting = 'ua_browser_windows'
        else:
            ua_browser_setting = 'ua_browser'
        self.ua_browser = self.addon.getSetting(ua_browser_setting) or DEFAULT_UA_BROWSER
        self.android_properties = {}
        self.user_agent = None
        self.basic_request_headers = {
            'referer': self.api_base,
            'user-agent': self.get_user_agent()
        }
        self.basic_request_headers.update(self.get_browser_headers())


    def log(self, msg):
        xbmc.log(str(msg), xbmc.LOGDEBUG)


    def build_url(self, query):
        return self.addon_url + '?' + urlencode(query)


    def gui_language(self):
        language = xbmc.getLanguage().split(' (')[0]
        return xbmc.convertLanguage(language, xbmc.ISO_639_1)


    def get_addon(self):
        return self.addon


    def get_datapath(self):
        return xbmcvfs.translatePath(self.get_addon().getAddonInfo('profile'))


    def get_filepath(self, file_name):
        if file_name.startswith('http'):
            file_name = file_name.split('/')[-1]
        return join(self.get_datapath(), file_name)


    def get_dialog(self):
        return xbmcgui.Dialog()


    def set_setting(self, key, value):
        return self.get_addon().setSetting(key, value)


    def get_setting(self, key):
        return self.get_addon().getSetting(key)


    def user_entitlements(self):
        # Read once instead of once per tile. Lazy on purpose: the setting is
        # written by setToken() during startup, after this object was built.
        if self.entitlements is None:
            self.entitlements = self.get_setting('entitlements').split(',')
        return self.entitlements


    def only_playable_content(self):
        if self.only_playable is None:
            self.only_playable = self.get_setting('show_only_playable_content') == 'true'
        return self.only_playable


    def get_string(self, id_):
        if id_ < 30000:
            src = xbmc
        else:
            src = self.get_addon()
        return src.getLocalizedString(id_)


    def dialog_ok(self, msg):
        self.get_dialog().ok(self.addon_name, msg)


    def dialog_yesno(self, msg):
        return self.get_dialog().yesno(self.addon_name, msg)


    def notification(self, title, msg, thumb, duration):
        self.get_dialog().notification(title, msg, thumb, duration)


    def b64dec(self, data):
        missing_padding = len(data) % 4
        if missing_padding != 0:
            data += '=' * (4 - missing_padding)
        return b64decode(data)


    def get_resource(self, text, prefix=''):
        if not self.resources_checked:
            # Revalidate the parsed file once per invocation. The label cache
            # below is only dropped when the file is re-read, so without this
            # a rewrite from another invocation would keep serving the labels
            # of the previous language until kodi is restarted.
            self.get_cache(self.resources)
            self.resources_checked = True
        key = (prefix, text)
        resource = _resource_cache.get(key)
        if resource is None:
            data_found = False
            data = self.get_cache(self.resources)
            if data.get('Strings'):
                strings = data['Strings']
                try:
                    text = strings[f"{prefix}{text.replace(' ', '')}"]
                    data_found = True
                except KeyError:
                    text = text.replace('_', ' ')
            resource = {'text': self.initcap(text), 'found': data_found}
            _resource_cache[key] = resource
        return resource.copy()


    def resources_outdated(self, language):
        # The startup service sets 'startup' on every kodi start, so the
        # startup block ran through setLanguage() and refetched the resource
        # strings every time. That is a 2 mb download for a file that rarely
        # changes, and it made the first page after a restart the slowest one.
        # Fetch it when the language changed, when it is gone or unusable, or
        # when the copy got old.
        if not self.get_setting('resources_language') == language:
            return True
        file_ = self.get_filepath(self.resources)
        if not xbmcvfs.exists(file_):
            return True
        stamp = self.cache_stamp(file_)
        if stamp < 0 or (time() - stamp) > RESOURCES_MAX_AGE:
            return True
        return not self.get_cache(self.resources).get('Strings')


    def logout(self):
        return self.dialog_yesno(self.get_resource('signout_body').get('text'))


    def time_now(self):
        return datetime.now().strftime(self.time_format)


    def time_stamp(self, str_date):
        return datetime.fromtimestamp(mktime(strptime(str_date, self.time_format)))


    def timedelta_total_seconds(self, timedelta):
        return int((timedelta.microseconds + (timedelta.seconds + timedelta.days * 24 * 3600) * 10 ** 6) / 10 ** 6)


    def utc2local(self, date_string):
        if str(date_string).startswith('2'):
            utc_dt = datetime(*(strptime(date_string, self.time_format)[0:6]))
            local_ts = timegm(utc_dt.timetuple())
            local_dt = datetime.fromtimestamp(local_ts)
            assert utc_dt.resolution >= timedelta(microseconds=1)
            return local_dt.replace(microsecond=utc_dt.microsecond).strftime(self.time_format)


    def uniq_id(self):
        if self.get_setting('device_id'):
            return self.get_setting('device_id')

        device_id = ''
        mac_addr = xbmc.getInfoLabel('Network.MacAddress')
        # hack response busy
        i = 0
        while not ':' in mac_addr and i < 3:
            i += 1
            sleep(1)
            mac_addr = xbmc.getInfoLabel('Network.MacAddress')
        if ':' in mac_addr:
            device_id = str(UUID(md5(mac_addr.encode('utf-8')).hexdigest()))
        elif xbmc.getCondVisibility('System.Platform.Android'):
            device_id = str(UUID(md5(self.get_android_uuid().encode('utf-8')).hexdigest()))

        if device_id == '':
            self.log(f'[{self.addon_id}] error: failed to get device id ({mac_addr})')
            self.dialog_ok(self.get_resource('error_4005_ConnectionLost').get('text'))
        self.set_setting('device_id', device_id)
        return device_id


    def open_is_settings(self):
        xbmcaddon.Addon(id='inputstream.adaptive').openSettings()


    def start_is_helper(self):
        helper = Helper(protocol='mpd', drm='widevine')
        return helper.check_inputstream()


    def days(self, title, now, start):
        if start and not title == 'Live':
            today = date.today()
            if now[:10] == start[:10]:
                return self.get_resource('tileLabelToday', 'browseui_').get('text')
            elif str(today + timedelta(days=1)) == start[:10]:
                return self.get_resource('tileLabelTomorrow', 'browseui_').get('text')
            else:
                for i in range(2, 8):
                    if str(today + timedelta(days=i)) == start[:10]:
                        return self.get_resource((today + timedelta(days=i)).strftime('%A'), 'calendar_').get('text')
        return self.get_resource(title, 'browseui_').get('text')


    def epg_date(self, date):
        return datetime.fromtimestamp(mktime(strptime(date, self.date_format)))


    def get_prev_day(self, date):
        return (date - timedelta(days=1))


    def get_next_day(self, date):
        return (date + timedelta(days=1))


    def get_date(self):
        dlg = self.get_dialog().numeric(1, self.get_string(30230))
        if dlg:
            spl = [s.strip() for s in dlg.split('/')]
            date = f'{spl[2]}-{spl[1]}-{spl[0]}'
            date = self.epg_date(date)
        else:
            date = self.get_today()
        return date


    def get_today(self):
        return xbmc.getInfoLabel('System.Date(yyyy-mm-dd)')


    def get_max_registrable_devices(self, token):
        token_data = loads(self.b64dec(token.split('.')[1]))
        maxRegistrableDevices = token_data.get('entitlements', {}).get('features', {}).get('DEVICE', {}).get('max_registered_devices', 6)

        return maxRegistrableDevices


    def get_entitlement_id(self, token):
        entitlement_id = ''

        token_data = loads(self.b64dec(token.split('.')[1]))
        entitlementSets = token_data.get('entitlements', {}).get('entitlementSets', [])
        if entitlementSets:
            for entitlementSet in entitlementSets:
                if entitlementSet.get('id'):
                    entitlement_id = entitlementSet.get('id')
                    break

        return entitlement_id


    def get_entitlements(self, token):
        entitlements = []

        token_data = loads(self.b64dec(token.split('.')[1]))
        entitlementSets = token_data.get('entitlements', {}).get('entitlementSets', [])
        if entitlementSets:
            for entitlementSet in entitlementSets:
                entitlements.extend(entitlementSet.get('entitlements', []))

        return entitlements


    def language(self, language, languages):
        gui_lang = self.gui_language()
        for i in languages:
            if i.lower() == gui_lang.lower():
                language = i
                break
        return language


    def portability_country(self, country, user_country):
        if user_country in self.portability_list:
            country = user_country
        return country


    def drop_resource_cache(self, file_):
        # Only the resource strings feed the label cache, so a write to any
        # other cache file must not throw the resolved labels away.
        if file_ == self.get_filepath(self.resources):
            _resource_cache.clear()


    def cache_stamp(self, file_):
        try:
            return int(xbmcvfs.Stat(file_).st_mtime())
        except Exception:
            return -1


    def get_cache(self, file_name):
        json_data = {}
        file_ = self.get_filepath(file_name)
        if xbmcvfs.exists(file_):
            stamp = self.cache_stamp(file_)
            cached = _file_cache.get(file_)
            if cached and cached[0] == stamp:
                return cached[1]
            try:
                f = xbmcvfs.File(file_, 'r')
                json_data = load(f)
                f.close()
            except Exception as e:
                self.log(f'[{self.addon_id}] get cache error: {e}')
            _file_cache[file_] = (stamp, json_data)
            self.drop_resource_cache(file_)
        return json_data


    def cache(self, file_name, data):
        file_ = self.get_filepath(file_name)
        try:
            f = xbmcvfs.File(file_, 'w')
            dump(data, f)
            f.close()
            _file_cache[file_] = (self.cache_stamp(file_), data)
            self.drop_resource_cache(file_)
        except Exception as e:
            self.log(f'[{self.addon_id}] cache error: {e}')


    def split_on_uppercase(self, s, keep_contiguous=False):
        string_length = len(s)
        is_lower_around = (lambda: s[i - 1].islower() or
                           string_length > (i + 1) and s[i + 1].islower())

        start = 0
        parts = []
        for i in range(1, string_length):
            if s[i].isupper() and (not keep_contiguous or is_lower_around()):
                parts.append(s[start: i])
                start = i
        parts.append(s[start:])

        return parts


    def initcap(self, text):
        if text.isupper() and len(text) > 3:
            text = capwords(text)
            text = text.replace('Dazn', 'DAZN')
        elif not text.isupper() and not ' ' in text:
            parts = self.split_on_uppercase(text, True)
            text = ' '.join(parts)
        return text


    def get_cdn(self, cdns):
        if not self.select_cdn:
            return ''

        ret = self.get_dialog().select(self.get_string(30023), cdns)
        if not ret == -1:
            return cdns[ret]
        else:
            return None


    def validate_pin(self, pin):
        result = False
        if len(pin) == 4 and pin.isdigit():
            result = True
        return result


    def youth_protection_pin(self, verify_age):
        pin = ''
        if verify_age:
            pin = self.get_dialog().input(f"{self.get_resource('setting_YouthProtection').get('text')}: {self.get_resource('n2_ageverificationPinEntry_body').get('text')}", type=xbmcgui.INPUT_ALPHANUM, option=xbmcgui.ALPHANUM_HIDE_INPUT)
        return pin


    def dialog_search(self):
        return self.get_dialog().input(self.get_resource('search_placeholder').get('text'), type=xbmcgui.INPUT_ALPHANUM)


    def get_dict_value(self, dict, key):
        key = key.lower()
        result = [dict[k] for k in dict if k.lower() == key]
        return result[0] if len(result) > 0 else ''


    def get_endpoint_service_path(self, endpoint, service_path):
        if endpoint == 'UserProfile' and service_path.lower().endswith('/userprofile') == False:
            service_path += 'userprofile' if service_path.endswith('/') else '/userprofile'
        return service_path


    def sort_endpoint_versions(self, versions):
        return sorted(versions, key=lambda x: '{0:0>8}'.format(x).lower())


    def init_api_endpoints(self, service_dict):
        from ..modules.urllib3 import PoolManager
        # Not used as a context manager on purpose, that closed the connection
        # after every probed endpoint and made each one handshake again.
        pool = PoolManager()

        endpoint_dict = dict()
        manual = self.get_setting('api_manual') == 'true'
        for key, value in API_ENDPOINTS.items():
            suffix = key[len('api_endpoint_'):]
            versions = service_dict.get(value).get('Versions')
            # Newest version last
            service_paths = [self.get_endpoint_service_path(value, versions[k].get('ServicePath')) for k in self.sort_endpoint_versions(versions)]

            # Cache the available urls, so they can be selected in the settings.
            cached_service_paths = '|'.join(service_paths)
            if self.get_setting(f'api_versions_{suffix}') != cached_service_paths:
                self.set_setting(f'api_versions_{suffix}', cached_service_paths)

            # In manual mode the url selected in the settings is kept as long as it is
            # still offered, otherwise (or in automatic mode) the newest working one is probed.
            service_path = self.get_setting(key) if manual else None
            if service_path not in service_paths:
                index = -1
                service_path = None
                while service_path is None:
                    service_path = service_paths[index]
                    if key in ['api_endpoint_signin', 'api_endpoint_signout', 'api_endpoint_refresh_access_token']:
                        method = 'POST'
                    else:
                        method = 'GET'
                    headers = self.get_basic_request_headers().copy()
                    res = pool.request(method, service_path, headers=headers)
                    if res.status == 404 or (res.status == 403 and self.get_dict_value(res.headers, 'content-type').startswith('application/json') == False):
                        index -= 1
                        service_path = None
                self.set_setting(key, service_path)
            endpoint_dict.update({key: service_path})
            if key == 'api_endpoint_resource_strings':
                self.resources = service_path

        return endpoint_dict


    def select_api_version(self, suffix):
        key = f'api_endpoint_{suffix}'
        service_paths = [p for p in self.get_setting(f'api_versions_{suffix}').split('|') if p]
        if key not in API_ENDPOINTS or not service_paths:
            self.dialog_ok(self.get_string(30054))
            return

        # Newest version first
        service_paths.reverse()
        current = self.get_setting(key)
        choice = self.get_dialog().select(f'{self.get_string(30052)}: {API_ENDPOINTS[key]}', service_paths, preselect=service_paths.index(current) if current in service_paths else -1)
        if choice < 0:
            return

        self.set_setting(key, service_paths[choice])
        # Resolve the endpoints again on the next start.
        self.set_setting('startup', 'true')


    def set_videoinfo(self, listitem, infolabels):

        videoinfotag = listitem.getVideoInfoTag()

        if infolabels.get('title') is not None:
            videoinfotag.setTitle(infolabels.get('title'))
        if infolabels.get('plot') is not None:
            videoinfotag.setPlot(infolabels.get('plot'))
        if infolabels.get('mpaa') is not None:
            videoinfotag.setMpaa(infolabels.get('mpaa'))
        if infolabels.get('genre') is not None:
            videoinfotag.setGenres(infolabels.get('genre'))
        if infolabels.get('studio') is not None:
            videoinfotag.setStudios(infolabels.get('studio'))
        if infolabels.get('episode') is not None:
            videoinfotag.setEpisode(infolabels.get('episode'))
        if infolabels.get('sortepisode') is not None:
            videoinfotag.setSortEpisode(infolabels.get('sortepisode'))
        if infolabels.get('tvshowtitle') is not None:
            videoinfotag.setTvShowTitle(infolabels.get('tvshowtitle'))
        if infolabels.get('premiered') is not None:
            videoinfotag.setPremiered(infolabels.get('premiered'))
        if infolabels.get('date') is not None:
            videoinfotag.setDateAdded(infolabels.get('date'))
        if infolabels.get('aired') is not None:
            videoinfotag.setFirstAired(infolabels.get('aired'))
        if infolabels.get('duration') is not None:
            videoinfotag.setDuration(infolabels.get('duration'))
        if infolabels.get('season') is not None:
            videoinfotag.setSeason(infolabels.get('season'))
        if infolabels.get('sortseason') is not None:
            videoinfotag.setSortSeason(infolabels.get('sortseason'))
        if infolabels.get('tagline') is not None:
            videoinfotag.setTagLine(infolabels.get('tagline'))
        if infolabels.get('mediatype') is not None:
            videoinfotag.setMediaType(infolabels.get('mediatype'))

        return listitem


    def set_streaminfo(self, listitem, streamlabels):

        videoinfotag = listitem.getVideoInfoTag()
        videostream = xbmc.VideoStreamDetail()

        if streamlabels.get('width') is not None:
            videostream.setWidth(streamlabels.get('width'))
        if streamlabels.get('height') is not None:
            videostream.setHeight(streamlabels.get('height'))
        if streamlabels.get('aspect') is not None:
            videostream.setAspect(streamlabels.get('aspect'))
        if streamlabels.get('duration') is not None:
            videostream.setDuration(streamlabels.get('duration'))
        if streamlabels.get('codec') is not None:
            videostream.setCodec(streamlabels.get('codec'))
        if streamlabels.get('stereoMode') is not None:
            videostream.setStereoMode(streamlabels.get('stereoMode'))
        if streamlabels.get('language') is not None:
            videostream.setLanguage(streamlabels.get('language'))

        videoinfotag.addVideoStream(videostream)

        return listitem


    def get_os_uname(self):
        # Fails on some systems
        try:
            return list(uname())
        except Exception:
            return ['Linux', 'hostname', 'kernel-ver', 'kernel-sub-ver', 'x86_64']


    def detect_ua_platform(self):
        if xbmc.getCondVisibility('System.Platform.Android'):
            return 'android'
        os_uname = self.get_os_uname()
        # linux on arm uses widevine from chromeos
        if os_uname[0] == 'Linux' and os_uname[4].lower().find('arm') != -1:
            return 'chromeos'
        if os_uname[0] == 'Linux':
            return 'linux'
        if os_uname[0] == 'Darwin':
            return 'macos'
        return 'windows'


    def get_ua_platform(self):
        platform = self.ua_platform
        if platform == 'auto':
            platform = self.detect_ua_platform()
        return platform if platform in USER_AGENT_CLIENT_HINT_PLATFORMS else DEFAULT_UA_PLATFORM


    def get_ua_browser(self):
        browsers = USER_AGENT_PLATFORM_BROWSERS[self.get_ua_platform()]
        return self.ua_browser if self.ua_browser in browsers else browsers[0]


    def get_browser_headers(self):
        browser = self.get_ua_browser()
        headers = {}
        if browser in USER_AGENT_CLIENT_HINTS:
            headers.update({
                'sec-ch-ua': USER_AGENT_CLIENT_HINTS[browser],
                'sec-ch-ua-mobile': '?1' if self.get_ua_platform() == 'android' else '?0',
                'sec-ch-ua-platform': f'"{USER_AGENT_CLIENT_HINT_PLATFORMS[self.get_ua_platform()]}"'
            })
        headers.update({
            'sec-fetch-dest': 'empty',
            'sec-fetch-mode': 'cors',
            'sec-fetch-site': 'cross-site'
        })
        return headers


    def get_user_agent(self):

        if self.user_agent:
            return self.user_agent

        platform = self.get_ua_platform()

        arch = self.get_os_uname()[4] or 'x86_64'
        # Windows and some arm systems report an architecture name that no
        # linux browser would send.
        arch = {'amd64': 'x86_64', 'x64': 'x86_64', 'arm64': 'aarch64'}.get(arch.lower(), arch)

        if platform == 'smarttv':
            system = 'SMART-TV; LINUX; Tizen 10.0'
        elif platform == 'android':
            # The android properties are only readable on android, elsewhere
            # the fallbacks are used.
            release = self.get_android_prop('ro.build.version.release', True) or '15'
            model = self.get_android_prop('ro.product.model', True) or 'Pixel 9'
            system = f'Linux; Android {release}; {model}'
        elif platform == 'chromeos':
            system = f'X11; CrOS {arch} 16181.61.0'
        elif platform == 'linux':
            system = f'X11; Linux {arch}'
        elif platform == 'macos':
            system = 'Macintosh; Intel Mac OS X 10_15_7'
        else:
            system = 'Windows NT 10.0; Win64; x64'

        browser = self.get_ua_browser()
        if browser == 'firefox':
            system = f'{system}; rv:{FIREFOX_VERSION}'

        self.user_agent = f'Mozilla/5.0 ({system}) {USER_AGENT_BROWSERS[browser]}'
        return self.user_agent


    def get_android_prop(self, key, exact_match=False):

        if xbmc.getCondVisibility('System.Platform.Android'):
            if len(self.android_properties.keys()) == 0:
                try:
                    from subprocess import check_output
                    prop_output = check_output(['/system/bin/getprop']).splitlines()
                    for prop in prop_output:
                        prop = prop.decode()
                        prop_k_v = prop.split(']: [')
                        if len(prop_k_v) == 2 and prop_k_v[0].startswith('[') and prop_k_v[1].endswith(']'):
                            self.android_properties.update({prop_k_v[0][1:]: prop_k_v[1][:-1]})
                    self.log(f'Found android properties {self.android_properties}')
                except Exception as e:
                    self.log(f'Getting android properties failed with exception: {e}')

            if exact_match is True and self.android_properties.get(key, None) is not None:
                return self.android_properties.get(key)
            else:
                for prop_key, prop_value in self.android_properties.items():
                    if prop_key.find(key) != -1:
                        return prop_value

            if exact_match is True:
                try:
                    from subprocess import check_output
                    prop_output = check_output(['/system/bin/getprop', key]).splitlines()
                    if len(prop_output) == 1 and len(prop_output) != 0:
                        prop = prop_output[0].decode()
                        self.android_properties.update({key: prop})
                        return prop
                except Exception as e:
                    self.log(f'Getting android property {key} with exception: {e}')


    def get_android_uuid(self):
        from subprocess import PIPE, Popen
        from re import sub
        values = ''
        try:
            # Due to the new android security we cannot get any type of serials
            sys_prop = ['ro.product.board', 'ro.product.brand', 'ro.product.device', 'ro.product.locale',
                        'ro.product.manufacturer', 'ro.product.model', 'ro.product.platform',
                        'persist.sys.timezone', 'persist.sys.locale', 'net.hostname']
            # Warning net.hostname property starting from android 10 is deprecated return empty
            with Popen(['/system/bin/getprop'], stdout=PIPE) as proc:
                output_data = proc.communicate()[0].decode('utf-8')
            list_values = output_data.splitlines()
            for value in list_values:
                value_splitted = sub(r'\[|\]|\s', '', value).split(':')
                if value_splitted[0] in sys_prop:
                    values += value_splitted[1]
        except Exception:
            pass
        return values


    def get_max_bw(self):
        return self.max_bw


    def get_timeshift_limit(self):
        # Seconds. 4 hours is also the default of inputstream.adaptive
        try:
            hours = int(self.get_setting('timeshift_hours'))
        except ValueError:
            hours = 4
        return hours * 60 * 60


    def get_kodi_version(self):
        return self.kodi_version


    def get_basic_request_headers(self):
        return self.basic_request_headers
