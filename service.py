import xbmc
import xbmcaddon
import xbmcvfs
import xbmcgui

import threading
import traceback
import json
import urllib.parse
import urllib.request
import sqlite3


ADDON_NAME = xbmcaddon.Addon().getAddonInfo("name")
ADDON_ICON = xbmcaddon.Addon().getAddonInfo("icon")


def log_exception(ex: BaseException):
    xbmc.log(
         "EXCEPTION Thrown in Python callback/script (execution continues):\n"
        f"Error Type: {type(ex)!r}\n"
        f"Error Contents: {ex.args[0] if len(ex.args) == 1 else ex.args if ex.args else str(ex)}\n"
        f"{''.join(traceback.format_exception(type(ex), ex, ex.__traceback__))}",
        level=xbmc.LOGERROR
    )


class IntroSkipData:
    def __init__(self, media_id: int, media_type: str):
        self.media_id: int = media_id
        self.media_type: str = media_type
        self.start_secs: float = None
        self.end_secs: float = None
        self._has_retrieved: bool = False

    def __eq__(self, other: object):
        if self is other:
            return True

        if other.__class__ is self.__class__:
            return self.media_id == other.media_id and \
                self.media_type == other.media_type #and \
                #self.start_secs == other.start_secs and \
                #self.end_secs == other.end_secs and \
                #self._has_retrieved == other._has_retrieved

        return NotImplemented

class JellyfinHack:
    _jellyfin_db_url: str = None
    _jellyfin_server: str = None
    _jellyfin_apikey: str = None

    if not _jellyfin_server:
        with open(xbmcvfs.translatePath("special://profile/addon_data/plugin.video.jellyfin/data.json")) as f:
            jf_servers = json.load(f)
        _jellyfin_apikey = jf_servers["Servers"][0]["AccessToken"]
        _jellyfin_server = jf_servers["Servers"][0]["address"]
        del jf_servers

    if not _jellyfin_db_url:
        db_path = None
        obj_map = None
        try:
            with open(xbmcvfs.translatePath("special://home/addons/plugin.video.jellyfin/jellyfin_kodi/objects/obj_map.json")) as f:
                obj_map = json.load(f)
            db_path = obj_map["jellyfin"]
        except Exception:
            pass

        if not db_path:
            db_path = "special://database/jellyfin.db"
        _jellyfin_db_url = f"file:{urllib.parse.quote(xbmcvfs.translatePath(db_path))}?mode=ro"

        del db_path; del obj_map

    @staticmethod
    def get_intro_start_and_end_seconds(kodi_id: int, media_type: str):# -> tuple[float, float]:
        jellyfin_itemid = JellyfinHack._get_jf_item_id_from_kodi_id(kodi_id, media_type)
        if not jellyfin_itemid:
            raise Exception(f"Could not find Jellyfin ItemID for {kodi_id}, {media_type}")

        req = urllib.request.Request(f"{JellyfinHack._jellyfin_server}/MediaSegments/{jellyfin_itemid}?includeSegmentTypes=Intro", headers={
            "Accept": "application/json",
            "Authorization": f"MediaBrowser Token=\"{JellyfinHack._jellyfin_apikey}\"",
            "Connection": "close",
        })
        with urllib.request.urlopen(req, timeout=2) as response:
            intro = json.load(response)["Items"][0]
            return intro["StartTicks"] / 10000000, intro["EndTicks"] / 10000000

    @staticmethod
    def _get_jf_item_id_from_kodi_id(kodi_id: int, media_type: str):# -> str | None:
        if not kodi_id or not media_type:
            return

        conn = sqlite3.connect(JellyfinHack._jellyfin_db_url, uri=True)
        try:
            if not (cursor := conn.cursor()):
                return

            try:
                if cursor.execute("SELECT jellyfin_id FROM jellyfin WHERE kodi_id = ? AND media_type = ?", (kodi_id, media_type,)):
                    if row := cursor.fetchone():
                        return row[0]
            finally:
                cursor.close()
        finally:
            conn.close()


class IntroSkipperService(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.intro_skip_data = None
        self.exit = threading.Event()
        self.event_run = threading.Event()
        self.lock_recv_data = threading.Lock()
        self.start()

    def run(self):
        while self.event_run.wait():
            if self.exit.is_set():
                return

            with self.lock_recv_data:
                intro_skip_data = self.intro_skip_data

                if intro_skip_data is None:
                    if not self.exit.is_set():
                        self.event_run.clear() # pause
                        continue
                    else:
                        return

            try:
                if not intro_skip_data._has_retrieved:
                    player = xbmc.Player()
                    try:
                        if player.isPlayingVideo():
                            start_secs, end_secs = JellyfinHack.get_intro_start_and_end_seconds(intro_skip_data.media_id, intro_skip_data.media_type)
                            end_secs -= 1.0 # subjectively good change
                            if end_secs > 1.0:
                                start_secs += 1.0 # subjectively good change
                                intro_skip_data.start_secs = start_secs
                                intro_skip_data.end_secs = end_secs
                                intro_skip_data._has_retrieved = True
                    except Exception as e:
                        log_exception(e)

                    with self.lock_recv_data:
                        if intro_skip_data != self.intro_skip_data:
                            continue

                        if intro_skip_data._has_retrieved:
                            self.intro_skip_data = intro_skip_data
                        else:
                            self.intro_skip_data = None # XXX:
                            continue

                if not player.isPlayingVideo():
                    with self.lock_recv_data:
                        if intro_skip_data is self.intro_skip_data:
                            self.intro_skip_data = None
                    continue

                curr_secs = player.getTime()
                if intro_skip_data.start_secs <= curr_secs < intro_skip_data.end_secs:
                    video_info = player.getVideoInfoTag()
                    if video_info.getDbId() == intro_skip_data.media_id and video_info.getMediaType() == intro_skip_data.media_type:
                        if self.exit.wait(1): # subjectively good change
                            return
                        player.seekTime(intro_skip_data.end_secs + 0.01)
                        duration = intro_skip_data.end_secs - intro_skip_data.start_secs
                        xbmcgui.Dialog().notification(ADDON_NAME, f"{duration:.0f} seconds of introduction skipped", ADDON_ICON, time=3000, sound=False)
                        curr_secs = player.getTime()
                    else:
                        curr_secs = intro_skip_data.end_secs + 1.0

                if curr_secs >= intro_skip_data.end_secs:
                    with self.lock_recv_data:
                        if intro_skip_data is self.intro_skip_data:
                            self.intro_skip_data = None

            except Exception as e:
                log_exception(e)
                with self.lock_recv_data:
                    if intro_skip_data is self.intro_skip_data:
                        self.intro_skip_data = None

            if self.exit.wait(2):
                return

    def set_media_info(self, media_id, media_type):
        with self.lock_recv_data:
            if media_type is not None and media_id is not None and media_id > 0:
                new = IntroSkipData(media_id=media_id, media_type=media_type)
                if self.intro_skip_data is None or self.intro_skip_data != new:
                    self.intro_skip_data = new
            else:
                self.intro_skip_data = None
        self.event_run.set()

    def stop(self):
        self.exit.set()
        with self.lock_recv_data:
            self.event_run.set()
        self.join(timeout=2)


class SkipPlayer(xbmc.Player):
    def __init__(self):
        super().__init__()
        self.service = IntroSkipperService()
        self.notification_sent = False

    def __del__(self):
        self.cleanup()

    def cleanup(self):
        if self.service:
            service = self.service
            self.service = None
            service.stop()

    def _end(self):
        self.notification_sent = False
        service = self.service
        if service is not None:
            service.set_media_info(None, None)

    def _set_media_info(self, video_info, media_id, media_type):
        service = self.service
        if service is None:
            return

        if media_type == "episode":
            ep = video_info.getEpisode()
            # sometimes, intros change every season. sometimes, s01e01 doesn't have an intro
            if (ep == 1) or (ep == 2 and video_info.getSeason() == 1):
                media_type = None
        else:
            media_type = None

        service.set_media_info(media_id, media_type)

    def onPlayBackStarted(self):
        self._end()

    # def _on_initial_notification(self, data):
    #     try:
    #         video_info = self.getVideoInfoTag()
    #     except Exception:
    #         return

    #     item = data["item"]
    #     self._set_media_info(video_info, item["id"], item["type"])
    #     self.notification_sent = True

    def onAVStarted(self):
        if self.notification_sent:
            return

        try:
            video_info = self.getVideoInfoTag()
        except Exception as e:
            log_exception(e)
            return

        self._set_media_info(video_info, video_info.getDbId(), video_info.getMediaType())
        self.notification_sent = True

    def onPlayBackStopped(self):
        self._end()

    def onPlayBackEnded(self):
        self._end()

    def onPlayBackError(self):
        self._end()


class SkipMonitor(xbmc.Monitor):
    def __init__(self):
        super().__init__()
        self.player = SkipPlayer()

    def __del__(self):
        self.cleanup()

    def cleanup(self):
        if self.player:
            self.player.cleanup()
            self.player = None

    # def onNotification(self, sender, method, data):
    #     if self.player is None:
    #         return

    #     if sender == "xbmc" and method == "Player.OnPlay":
    #         try:
    #             data = json.loads(data)
    #             xbmc.log(f"Player.OnPlay: {data}", level=xbmc.LOGINFO)
    #             self.player._on_initial_notification(data)
    #         except Exception:
    #             return


if __name__ == "__main__":
    monitor = SkipMonitor()
    monitor.waitForAbort()
    monitor.cleanup()
    del monitor
