#########################################################################################################
#  OpenATVreader, coded by Mr.Servo @ openATV 2024 -2026                                                #
#  -----------------------------------------------------------------------------------------------------#
#  This plugin is licensed under the GNU version 3.0 <https://www.gnu.org/licenses/gpl-3.0.en.html>.    #
#  This plugin is NOT free software. It is open source, you are allowed to modify it (if you keep       #
#  the license), but it may not be commercially distributed. Advertise with this tool is not allowed.   #
#  For other uses, permission from the authors is necessary.                                            #
#########################################################################################################
from glob import glob
from hashlib import sha256
from os import linesep, makedirs, rename
from os.path import dirname, exists, join
from re import compile, split, sub
from shutil import copy2, rmtree, which
from struct import unpack
from tempfile import mkdtemp
from threading import Lock
from urllib.parse import parse_qs, urlparse

from enigma import BT_KEEP_ASPECT_RATIO, BT_SCALE, detectImageType, ePicLoad, ePoint, eServiceReference, eSize, eTimer
from Components.ActionMap import ActionMap, NumberActionMap
from Components.ConditionalWidget import BlinkingWidget
from Components.Console import Console
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.Sources.List import List
from Components.Sources.StaticText import StaticText
from Screens.InfoBar import MoviePlayer
from Screens.LogManager import LogManagerViewLog
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Tools.BoundFunction import boundFunction
from Tools.Directories import resolveFilename, SCOPE_CONFIG, SCOPE_PLUGINS
from Tools.LoadPixmap import LoadPixmap
from twisted.internet.reactor import callFromThread, callInThread

from . import __version__
from .forumparser import fparser, fpglobals


class ATVGlobals:
	VERSION = f"v{__version__}"
	PLACE_HOLDER = "{iconspath}"
	ICONS_PATH = resolveFilename(SCOPE_PLUGINS, "Extensions/OpenATVreader/icons")
	AVATAR_PATH = mkdtemp(prefix="openatvreader-")
	IMAGE_PATH = join(AVATAR_PATH, "postimages")  # images of posts, removed together with the avatars
	FAVORITEN = resolveFilename(SCOPE_CONFIG, "openatvreader_fav.dat")
	POSTSPERMAIN = 5  # quantity of post in view 'latest posts'
	POSTSPERTHREAD = 20  # quantity of post in view 'thread'
	MODULE_NAME = __name__.split(".")[-2]
	PLEASE_WAIT = "bitte warten..."


atvglobals = ATVGlobals


class ATVHelper(Screen):
	avatar_dl_list: list[str]

	def handle_avatar(self, widget, pix_url: str, callback=None):
		avatar_pix = None
		url_file_name = ""
		file_path: str = join(atvglobals.AVATAR_PATH, "unknown.png")
		if pix_url:
			if pix_url.startswith("./"):  # in case it's an plugin avatar ('unknown.png' and 'user_stat.png')
				file_path = join(atvglobals.AVATAR_PATH, pix_url.replace("./", ""))
			else:
				url_file_name = f"{pix_url[pix_url.rfind("?avatar=") + 8:]}"
				if url_file_name:  # possibly the file name had to be renamed according to the correct image type
					pics_list = glob(join(atvglobals.AVATAR_PATH, f"{url_file_name.split(".")[0]}.*"))
					file_path = pics_list[0] if pics_list else ""  # use first hit found
		if file_path and exists(file_path):
			try:
				avatar_pix = LoadPixmap(cached=True, path=file_path)
			except Exception as error:  # noqa: BLE001 - a broken avatar file must not stop the plugin
				print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'handleAvatar': {error}!")
			if pix_url in self.avatar_dl_list:
				self.avatar_dl_list.remove(pix_url)
		elif pix_url not in self.avatar_dl_list:  # avoid multiple threaded downloads of equal avatars
			self.avatar_dl_list.append(pix_url)
			if callback and url_file_name:
				callInThread(callback, widget, pix_url, join(atvglobals.AVATAR_PATH, url_file_name))
		return avatar_pix, file_path

	def download_avatar(self, url, file_path):  # file extensions in url could be wrong
		err_msg, binary_data = fparser.getBinaryData(url)
		if err_msg:
			print(f"[{atvglobals.MODULE_NAME}] ERROR in module downloadAvatar': {err_msg}!")
			err_text = f"Der OpenA.TV Server ist zur Zeit nicht erreichbar.\n{err_msg}"
			self.session.open(MessageBox, err_text, MessageBox.TYPE_INFO, timeout=30, close_on_any_key=True)
			return
		if binary_data:
			try:
				with open(file_path, "wb") as f:
					f.write(binary_data)
			except OSError as err_msg:
				print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'downloadAvatar': {err_msg}!")
				self.session.open(MessageBox, err_msg, MessageBox.TYPE_INFO, timeout=30, close_on_any_key=True)
			file_parts = file_path.split(".")
			extension = {0: "png", 1: "jpg", 3: "gif", 4: "svg", 5: "webp"}.get(detectImageType(file_path), file_parts[1])
			if extension != file_parts[1]:  # Some avatars could be incorrectly listed in 'url' as .GIF although they are .JPG or .PNG
				new_fname = f"{file_parts[0]}.{extension}"
				rename(file_path, new_fname)  # rename with correct extension

	def cache_name(self, url):  # unique file name for the cache of downloaded files
		return sha256(url.encode()).hexdigest()

	def find_post_image(self, url):
		pics_list = glob(join(atvglobals.IMAGE_PATH, f"{self.cache_name(url)}.*"))
		pics_list = [pic for pic in pics_list if not pic.endswith(".tmp")]
		return pics_list[0] if pics_list else ""

	def find_video_thumb(self, url):
		file_path = join(atvglobals.IMAGE_PATH, f"{self.cache_name(url)}_video.jpg")
		return file_path if exists(file_path) else ""

	def create_video_thumb(self, url, callback, seek="3"):  # grabs a frame of the video with ffmpeg (fetches only the needed parts), calls callback(errMsg, filePath)
		ffmpeg = which("ffmpeg")
		if not ffmpeg:
			callback("ffmpeg ist nicht installiert", "")
			return
		file_path = join(atvglobals.IMAGE_PATH, f"{self.cache_name(url)}_video.jpg")
		try:
			makedirs(atvglobals.IMAGE_PATH, mode=0o700, exist_ok=True)
		except OSError as error:
			callback(str(error), "")
			return
		if not hasattr(self, "thumbConsole"):
			self.thumb_console = Console()
		cmd = [ffmpeg, ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-rw_timeout", "20000000", "-ss", seek, "-i", url, "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "3", file_path]
		self.thumb_console.ePopen(cmd, self.video_thumb_finished, (url, callback, seek, file_path))

	def video_thumb_finished(self, data, ret_val, extra_args):
		url, callback, seek, file_path = extra_args
		if getattr(self, "closed", False):  # screen was closed meanwhile (ffmpeg got killed)
			return
		if ret_val == 0 and exists(file_path):
			callback("", file_path)
		elif seek != "0":  # e.g. a video shorter than 3 seconds: take the first frame
			self.create_video_thumb(url, callback, "0")
		else:
			callback(data.strip() or f"ffmpeg returncode {ret_val}", "")

	def download_post_image(self, url):  # returns (errMsg, filePath)
		err_msg, binary_data = "", b""
		for _ in range(2):  # external image hosts are sometimes slow, so try twice with a longer timeout
			err_msg, binary_data = fparser.getBinaryData(url, timeout=(10, 20), checkStatus=True)
			if not err_msg:
				break
		if err_msg or not binary_data:
			return err_msg or "keine Daten erhalten", ""
		temp_path = join(atvglobals.IMAGE_PATH, f"{self.cache_name(url)}.tmp")
		try:
			makedirs(atvglobals.IMAGE_PATH, mode=0o700, exist_ok=True)
			with open(temp_path, "wb") as f:
				f.write(binary_data)
			extension = {0: "png", 1: "jpg", 3: "gif", 4: "svg", 5: "webp"}.get(detectImageType(temp_path))
			if not extension:
				return "unbekanntes Bildformat", ""
			file_path = temp_path.replace(".tmp", f".{extension}")
			rename(temp_path, file_path)
			return "", file_path
		except OSError as error:
			return str(error), ""

	def get_image_size(self, file_path):  # reads (width, height) from the image header, (0, 0) if unknown
		if not file_path:
			return 0, 0
		try:
			with open(file_path, "rb") as f:
				data = f.read()
			if data[:8] == b"\x89PNG\r\n\x1a\n":
				return unpack(">II", data[16:24])
			if data[:6] in (b"GIF87a", b"GIF89a"):
				return unpack("<HH", data[6:10])
			if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
				if data[12:16] == b"VP8X":
					return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
				if data[12:16] == b"VP8 ":
					width, height = unpack("<HH", data[26:30])
					return width & 0x3FFF, height & 0x3FFF
				if data[12:16] == b"VP8L":
					bits = int.from_bytes(data[21:25], "little")
					return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
			if data[:2] == b"\xff\xd8":
				pos = 2
				while pos + 9 < len(data):
					if data[pos] != 0xFF:
						pos += 1
						continue
					marker = data[pos + 1]
					if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):  # start of frame
						height, width = unpack(">HH", data[pos + 5:pos + 9])
						return width, height
					if marker == 0xFF or 0xD0 <= marker <= 0xD9 or marker == 0x01:  # fill byte or marker without length
						pos += 1 if marker == 0xFF else 2
						continue
					pos += 2 + unpack(">H", data[pos + 2:pos + 4])[0]
		except (OSError, IndexError, ValueError) as error:
			print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'getImageSize': {error}!")
		return 0, 0

	def load_scaled_pixmap(self, file_path, width, height):  # decodes the image directly in the needed size (saves memory)
		if not file_path:
			return None
		pic_load = ePicLoad()
		pic_load.setPara((width, height, 1, 1, False, 1, "#00000000"))
		return pic_load.getData() if pic_load.startDecode(file_path, 0, 0, False) == 0 else None

	def play_video(self, url, videotitle, description):
		sref = eServiceReference(4097, 0, url)
		sref.setName(f"{videotitle} - {description}" if len(f"{videotitle} - {description}") < 30 else videotitle)
		try:
			self.session.open(MoviePlayer, sref, fromMovieSelection=False)
		except TypeError:  # in case the image doesn't support 'fromMovieSelection'
			self.session.open(MoviePlayer, sref)

	def show_pic(self, widget, file_path, show=True, scale=True):
		if scale:
			widget.instance.setPixmapScaleFlags(BT_SCALE | BT_KEEP_ASPECT_RATIO)
		widget.instance.setPixmapFromFile(file_path, True)
		if show:
			widget.show()

	def get_iconpath(self, icon_name):
		return join(atvglobals.ICONS_PATH, f"{icon_name}.png")

	def favorite_exists(self, session, favname, favlink):
		self.session = session
		favfound = False
		if favname and favlink and exists(atvglobals.FAVORITEN):
			try:
				with open(atvglobals.FAVORITEN) as f:
					for line in f.read().split("\n"):
						if favlink in line:
							favfound = True
							break
			except OSError as err_msg:
				self.session.open(MessageBox, f"Favoriten konnten nicht gelesen werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
		return favfound

	def write_favorite(self, session, favname, favlink):
		self.session = session
		if favname and favlink and exists(atvglobals.FAVORITEN):
			try:
				with open(atvglobals.FAVORITEN, "a") as f:
					f.write(f"{favname}\t{favlink}{linesep}")
			except OSError as err_msg:
				self.session.open(MessageBox, f"Favoriten konnten nicht geschrieben werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)


class BlinkingLabel(Label, BlinkingWidget):
	def __init__(self, text=""):
		Label.__init__(self, text=text)
		BlinkingWidget.__init__(self)


class GetNumber(ATVHelper):
	skin = """
	<screen name="GetNumber" position="center,center" size="150,100" backgroundColor="#1A0F0F0F" flags="wfNoBorder" resolution="1280,720" title=" ">
		<widget source="number" render="Label" position="center,center" size="150,100" font="Regular;44" halign="center" valign="center" transparent="1" zPosition="1" />
		<ePixmap position="113,73" size="35,25" pixmap="{iconspath}/keypad.png" alphatest="blend" scaleFlags="1" zPosition="1" />
	</screen>"""

	def __init__(self, session, number):
		self.skin = self.skin.replace(atvglobals.PLACE_HOLDER, atvglobals.ICONS_PATH)
		Screen.__init__(self, session)
		self.field = str(number)
		self["version"] = StaticText(atvglobals.VERSION)
		self["headline"] = StaticText()
		self["number"] = StaticText(self.field)
		self["actions"] = NumberActionMap([
			"NumberActions",
			"OkCancelActions"], {
				"ok": self.key_ok,
				"cancel": self.quit,
				"1": self.key_number,
				"2": self.key_number,
				"3": self.key_number,
				"4": self.key_number,
				"5": self.key_number,
				"6": self.key_number,
				"7": self.key_number,
				"8": self.key_number,
				"9": self.key_number,
				"0": self.key_number
		})
		self.timer = eTimer()
		self.timer.callback.append(self.key_ok)
		self.timer.start(2000, True)

	def key_number(self, number):
		self.timer.start(2000, True)
		self.field = f"{self.field}{number}"
		self["number"].setText(self.field)
		if len(self.field) >= 4:
			self.key_ok()

	def key_ok(self):
		self.timer.stop()
		self.close(int(self["number"].getText()))

	def quit(self):
		self.timer.stop()
		self.close(0)


class ATVReaderFav(ATVHelper):
	skin = """
	<screen name="ATVReaderFav" position="center,center" size="966,546" backgroundColor="#1A0F0F0F" resolution="1280,720" title=" ">
		<ePixmap position="10,10" size="300,50" pixmap="{iconspath}/openATV.png" alphatest="blend" scaleFlags="1" zPosition="1" />
		<widget source="version" render="Label" position="290,36" size="43,21" font="Regular;16" halign="left" valign="center" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="headline" render="Label" position="330,28" size="630,30" font="Regular;24" halign="left" valign="center" wrap="ellipsis" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<eLabel position="13,66" size="940,1" backgroundColor="#00C5C5C5" zPosition="1" />
		<widget source="favMenu" render="Listbox" position="13,73" size="940,420" scrollbarMode="showOnDemand" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1">
			<convert type="TemplatedMultiContent">
				{"template": [
				MultiContentEntryText(pos=(0,0), size=(1200,30), font=0, color="grey", color_sel="white" , flags=RT_HALIGN_LEFT, text=0)  # favorite
				],
				"fonts": [gFont("Regular",22)],
				"itemHeight":30
				}
			</convert>
		</widget>
		<eLabel name="button_red" position="14,502" size="10,38" backgroundColor="#00821c17,#00fe0000,vertical" zPosition="1" />
		<eLabel name="button_blue" position="644,502" size="10,38" backgroundColor="#101093,#4040ff,vertical" zPosition="1" />
		<widget source="key_red" render="Label" position="36,502" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_blue" render="Label" position="666,502" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
	</screen>"""

	def __init__(self, session, thread_links):
		self.thread_links = thread_links
		self.skin = self.skin.replace(atvglobals.PLACE_HOLDER, atvglobals.ICONS_PATH)
		Screen.__init__(self, session)
		self.count = 0
		self.favlist = []
		self.ready = False
		self["version"] = StaticText(atvglobals.VERSION)
		self["headline"] = StaticText("Favoriten")
		self["key_red"] = StaticText("Favorit entfernen")
		self["key_blue"] = StaticText("Startseite")
		self["favMenu"] = List([])
		self["actions"] = ActionMap([
			"OkCancelActions",
			"DirectionActions",
			"ColorActions"], {
				"ok": self.key_ok,
				"cancel": self.key_exit,
				"down": self.key_page_down,
				"up": self.key_page_up,
				"red": self.key_red,
				"blue": self.key_blue
		}, -1)
		self.onLayoutFinish.append(self.make_fav)

	def make_fav(self):
		self.ready = False
		self.count = 0
		menutexts = []
		if exists(atvglobals.FAVORITEN):
			try:
				with open(atvglobals.FAVORITEN) as f:
					for line in f.read().split(linesep):
						if "\t" in line:
							self.count += 1
							favline = line.split("\t")
							favname = favline[0].strip()
							url = favline[1].strip()
							self.favlist.append((favname, url))
							menutexts.append(favname)
			except OSError as err_msg:
				self.session.open(MessageBox, f"Favoriten konnten nicht gelesen werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
			if not self.count:
				title = "{keine Einträge vorhanden}"
				self.favlist.append((title, "", ""))
				menutexts.append(title)
			self["favMenu"].updateList(menutexts)
		self.ready = True

	def key_ok(self):
		curridx = self["favMenu"].getCurrentIndex()
		if self.favlist:
			favlink = self.favlist[curridx][1]
			if favlink:
					self.session.openWithCallback(self.key_ok_cb, ATVReaderMain, thread_links=self.thread_links, favlink=favlink, fav_menu=True)

	def key_ok_cb(self, home=False):
		if home:
			self.close(True)

	def key_red(self):
		if exists(atvglobals.FAVORITEN):
			curridx = self["favMenu"].getCurrentIndex()
			favname = self.favlist[curridx][0]
			favlink = self.favlist[curridx][1]
			if favname and favlink:
				self.session.openWithCallback(boundFunction(self.key_red_cb, favname, favlink), MessageBox, f"'{favname}'\n\naus den Favoriten entfernen?\n", MessageBox.TYPE_YESNO, timeout=30, default=False)

	def key_red_cb(self, favname, favlink, answer):
		if answer is True:
			data = ""
			try:
				with open(atvglobals.FAVORITEN) as f:
					for line in f.read().split("\n"):
						if favlink not in line and line != "\n" and line != "":
							data += f"{line}{linesep}"
			except OSError as err_msg:
				self.session.open(MessageBox, f"Favoriten konnten nicht gelesen werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
			try:
				with open(f"{atvglobals.FAVORITEN}.new", "w") as f:
					f.write(data)
				rename(f"{atvglobals.FAVORITEN}.new", atvglobals.FAVORITEN)
			except OSError as err_msg:
				self.session.open(MessageBox, f"Favoriten konnten nicht gelesen werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
			self.favlist = []
			self.make_fav()

	def key_blue(self):
		if self.ready:  # wait on thread was finished
			self.close(True)

	def key_page_down(self):
		self["favMenu"].down()

	def key_page_up(self):
		self["favMenu"].up()

	def key_exit(self):
		if self.ready:  # wait on thread was finished
			self.close()


class ATVReaderPost(ATVHelper):
	skin = """
	<screen name="ATVReaderPost" position="center,center" size="1233,680" backgroundColor="#1A0F0F0F" resolution="1280,720" title=" ">
		<ePixmap position="10,10" size="300,50" pixmap="{iconspath}/openATV.png" alphatest="blend" scaleFlags="1" zPosition="1" />
		<widget source="version" render="Label" position="290,36" size="43,21" font="Regular;16" halign="left" valign="center" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="headline" render="Label" position="330,28" size="630,30" font="Regular;24" halign="left" valign="center" wrap="1" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget name="waiting" position="340,29" size="750,30" font="Regular;20" halign="left" valign="bottom" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="global.CurrentTime" render="Label" position="1080,6" size="130,40" font="Regular;30" noWrap="1" halign="right" valign="top" foregroundColor="#00FFFFFF" backgroundColor="#1A0F0F0F" transparent="1">
			<convert type="ClockToText">Default</convert>
		</widget>
		<widget source="global.CurrentTime" render="Label" position="940,10" size="140,26" font="Regular;20" noWrap="1" halign="right" valign="bottom" foregroundColor="#00FFFFFF" backgroundColor="#1A0F0F0F" transparent="1">
			<convert type="ClockToText">Format:%A</convert>
		</widget>
		<widget source="global.CurrentTime" render="Label" position="940,34" size="140,26" font="Regular;20" noWrap="1" halign="right" valign="bottom" foregroundColor="#00FFFFFF" backgroundColor="#1A0F0F0F" transparent="1">
			<convert type="ClockToText">Format:%e. %B</convert>
		</widget>
		<widget source="postid" render="Label" position="1080,36" size="130,26" font="Regular;16" halign="right" valign="center" foregroundColor="grey" transparent="1" zPosition="1" />
		<eLabel position="13,66" size="1200,1" backgroundColor="#00C5C5C5" zPosition="1" />
		<widget name="avatar" position="21,72" size="69,69" alphatest="blend" scaleFlags="1" transparent="1" zPosition="1" />
		<widget name="online" position="24,144" size="64,16" alphatest="blend" scaleFlags="1" transparent="1" zPosition="1" />
		<widget source="username" render="Label" position="113,76" size="266,30" font="Regular;24" halign="center" valign="center" transparent="1" zPosition="1" foregroundColor="#0092cbdf" />
		<widget source="usertitle" render="Label" position="113,133" size="266,28" font="Regular;21" halign="center" valign="center" foregroundColor="grey" transparent="1" zPosition="1" />
		<widget name="userrank" position="173,106" size="150,26" alphatest="blend" scaleFlags="1" transparent="1" zPosition="1" />
		<widget source="postcnt" render="Label" position="426,80" size="200,28" font="Regular;21" halign="left" valign="center" foregroundColor="#0092cbdf" transparent="1" zPosition="1" />
		<widget source="thxgiven" render="Label" position="426,106" size="266,28" font="Regular;21" halign="left" valign="center" foregroundColor="#00b2b300" transparent="1" zPosition="1" />
		<widget source="thxreceived" render="Label" position="426,133" size="266,28" font="Regular;21" halign="left" valign="center" foregroundColor="#005fb300" transparent="1" zPosition="1" />
		<widget source="residence" render="Label" position="866,80" size="333,28" font="Regular;21" halign="right" valign="center" foregroundColor="#0092cbdf" transparent="1" zPosition="1" />
		<widget source="registered" render="Label" position="866,106" size="333,28" font="Regular;21" halign="right" valign="center" foregroundColor="#00b2b300" transparent="1" zPosition="1" />
		<widget source="datum" render="Label" position="866,133" size="333,28" font="Regular;21" halign="right" valign="center" foregroundColor="#005fb300" transparent="1" zPosition="1" />
		<eLabel position="13,166" size="1200,1" backgroundColor="#00C5C5C5" zPosition="1" />
		<widget name="textarea" position="26,186" size="1160,433" font="Regular;24" halign="left" foregroundColor="white" alphatest="blend" scaleFlags="1" transparent="1" zPosition="0" />
		<widget name="scrollbar" position="1196,186" size="2,433" backgroundColor="#00505050" zPosition="1" />
		<widget name="scrollthumb" position="1194,186" size="6,40" backgroundColor="#00b3b3b3" zPosition="2" />
		<widget name="picframe" position="26,186" size="10,10" backgroundColor="#00ffcc00" zPosition="0" />
		<widget name="codebg0" position="26,186" size="10,10" backgroundColor="#00283038" zPosition="0" />
		<widget name="codebg1" position="26,186" size="10,10" backgroundColor="#00283038" zPosition="0" />
		<widget name="codebg2" position="26,186" size="10,10" backgroundColor="#00283038" zPosition="0" />
		<widget name="codebg3" position="26,186" size="10,10" backgroundColor="#00283038" zPosition="0" />
"""
	# pool of widgets for the visible text blocks and images, positioned at runtime
	skin += "".join(f'<widget name="text{no}" position="26,186" size="1160,30" font="Regular;24" halign="left" foregroundColor="white" alphatest="blend" scaleFlags="1" transparent="1" zPosition="1" />\n' for no in range(12))
	skin += "".join(f'<widget name="pic{no}" position="26,186" size="10,10" alphatest="blend" scaleFlags="1" transparent="1" zPosition="1" />\n' for no in range(6))
	skin += "".join(f'<widget name="vidlabel{no}" position="26,186" size="170,34" font="Regular;20" halign="center" valign="center" foregroundColor="white" backgroundColor="#00000000" zPosition="2" />\n' for no in range(6))
	skin += """		<eLabel name="button_red" position="14,636" size="10,38" backgroundColor="#00821c17,#00fe0000,vertical" zPosition="1" />
		<eLabel name="button_green" position="224,636" size="10,38" backgroundColor="#00006600,#0024a424,vertical" zPosition="1" />
		<eLabel name="button_yellow" position="434,636" size="10,38" backgroundColor="#007a6213,#00e6c619,vertical" zPosition="1" />
		<eLabel name="button_blue" position="644,636" size="10,38" backgroundColor="#101093,#4040ff,vertical" zPosition="1" />
		<widget source="key_red" render="Label" position="36,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_green" render="Label" position="246,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_yellow" render="Label" position="456,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_blue" render="Label" position="666,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
	</screen>"""

	TEXTWIDGETS = 12  # size of the widget pools in the skin
	PICWIDGETS = 6
	BLOCKGAP = 8  # vertical space around images
	MAXIMAGEHEIGHT = 0.75  # images take max. 3/4 of the text area height, so text above/below stays visible while scrolling
	MARKER = compile(r"\[(Link|Bild|Video|Datei)\u00a0(\d+)\]")  # markers in the text, joined by a no-break space so they never get wrapped
	MAXTEXTFILE = 8 * 1024 * 1024  # text attachments are cut after 8 MiB
	COLORLINK = "\\c0092cbdf"  # eLabel color codes
	COLORSELECTED = "\\c00ffcc00"
	COLORRESET = "\\C"
	COLORCODE = "\\c00b8e0b8"
	COLORCODEHEAD = "\\c00909090"
	CODEWIDGETS = 4  # backgrounds of the visible code blocks
	CODEINDENT = "\u00a0" * 3

	def __init__(self, session, thread_title, post_id, fav_menu, thread_links):
		self.skin = self.skin.replace(atvglobals.PLACE_HOLDER, atvglobals.ICONS_PATH)
		mandatory_widgets = ["textarea", "picframe", "scrollthumb", f"text{self.TEXTWIDGETS - 1}", f"pic{self.PICWIDGETS - 1}", f"vidlabel{self.PICWIDGETS - 1}", f"codebg{self.CODEWIDGETS - 1}"]
		Screen.__init__(self, session, mandatoryWidgets=mandatory_widgets)  # an incomplete skin screen (e.g. of an older plugin version) is ignored, the embedded skin is used
		self.post_id = post_id
		self.thread_title = thread_title
		self.fav_menu = fav_menu
		self.thread_links = thread_links
		self.ready = False
		self.avatar_dl_list = []  # is required, don't remove
		self.post_no = ""
		self.user_name = ""
		self.links, self.images, self.videos, self.files = [], [], [], []
		self.text_files = set()  # indexes of the attachments which are text files
		self.content = ""
		self.image_files, self.video_thumbs, self.pixmap_cache = {}, {}, {}  # {index: filePath} of images & video thumbnails, decoded pixmaps {(mediaType, index, width, height): pixmap}
		self.rows, self.top_row, self.line_height = [], 0, 0  # layout rows: ("text", line, height) or ("pic", (imageIndex, width, height), height)
		self.targets, self.selected = [], None  # images, videos, files & links which can be opened with OK: (rowNo, "image"|"video"|"file"|"link", index, occurrence in row)
		self.closed = False
		self["waiting"] = BlinkingLabel(atvglobals.PLEASE_WAIT)
		self["waiting"].startBlinking()
		self["waiting"].show()
		self["version"] = StaticText(atvglobals.VERSION)
		for widget in ["headline", "postid", "username", "usertitle", "postcnt", "thxgiven", "thxreceived", "registered", "residence", "datum", "key_green"]:
			self[widget] = StaticText()
		for widget in ["online", "avatar", "userrank", "button_green"]:
			self[widget] = Pixmap()
		self["button_green"].hide()
		self["textarea"] = Label()  # invisible: defines the text area and is used to measure the height of text blocks
		self["textarea"].hide()
		for widget_no in range(self.TEXTWIDGETS):
			self[f"text{widget_no}"] = Label()
		for widget_no in range(self.PICWIDGETS):
			self[f"pic{widget_no}"] = Pixmap()
			self[f"pic{widget_no}"].hide()
			self[f"vidlabel{widget_no}"] = Label()
			self[f"vidlabel{widget_no}"].hide()
		for widget in ["scrollbar", "scrollthumb", "picframe"] + [f"codebg{widget_no}" for widget_no in range(self.CODEWIDGETS)]:
			self[widget] = Label()
			self[widget].hide()
		self["key_red"] = StaticText("Favorit hinzufügen")
		self["key_yellow"] = StaticText("Favoriten aufrufen")
		self["key_blue"] = StaticText("Startseite")
		self["NumberActions"] = ActionMap([
			"NumberActions",
			"OkCancelActions",
			"DirectionActions",
			"ChannelSelectBaseActions",
			"ColorActions"], {
				"ok": self.key_ok,
				"cancel": self.key_exit,
				"down": self.key_down,
				"up": self.key_up,
				"right": self.key_page_down,
				"left": self.key_page_up,
				"nextBouquet": self.key_page_down,
				"prevBouquet": self.key_page_up,
				"red": self.key_red,
				"green": self.key_green,
				"yellow": self.key_yellow,
				"blue": self.key_blue
		}, -1)
		self.onLayoutFinish.append(self.on_layout_finished)
		self.onClose.append(self.set_closed)

	def on_layout_finished(self):
		callInThread(self.make_post)

	def set_closed(self):
		self.closed = True  # running download threads must not touch the widgets anymore
		if hasattr(self, "thumbConsole"):
			self.thumb_console.killAll()

	def make_post(self):
		err_msg, post_dict = fparser.parsePost(self.post_id)
		callFromThread(self.show_post, err_msg, post_dict)  # the page layout has to be done in the main thread

	def show_post(self, err_msg, post_dict):
		if self.closed:
			return
		self.ready = False
		if err_msg:
			self["waiting"].stopBlinking()
			self.ready = True  # otherwise the screen could not be closed anymore
			self.session.open(MessageBox, f"FEHLER: {err_msg}", type=MessageBox.TYPE_ERROR, timeout=5, close_on_any_key=True)
			return
		if post_dict:
			self.post_no = post_dict.get("postNumber", "")
			self.user_name = post_dict.get("userName", "")
			self.thread_title = post_dict.get("threadTitle", "") or self.thread_title  # linked posts could be part of another thread
			self.links, self.images, self.videos = post_dict.get("links", []), post_dict.get("images", []), post_dict.get("videos", [])
			self.files = post_dict.get("files", [])
			if self.images or self.videos:
				self["key_green"].setText("Medien anzeigen")
				self["button_green"].show()
			_, file_path = self.handle_avatar(self["avatar"], post_dict.get("avatarUrl", ""), self.handle_avatar_show)
			self.show_pic(self["avatar"], f"{file_path if file_path and exists(file_path) else join(atvglobals.AVATAR_PATH, "unknown.png")}")
			user_rank = post_dict.get("userRank", "")
			self.handle_icon(self["userrank"], user_rank, self.handle_icon_show)
			online = post_dict.get("online", "")
			self.show_pic(self["online"], self.get_iconpath("online" if online else "offline"))
			self["waiting"].stopBlinking()
			self["headline"].setText(f"THEMA: {self.thread_title}")
			self["postid"].setText(f"ID: {self.post_id}")
			self["username"].setText(self.user_name)
			self["usertitle"].setText(post_dict.get("userTitle", ""))
			self["postcnt"].setText(post_dict.get("postsCounter", "0"))
			self["thxgiven"].setText(post_dict.get("thxGiven", "{keine}"))
			self["thxreceived"].setText(post_dict.get("thxReceived", "{keine})"))
			self["residence"].setText(f"{post_dict.get("residence", "{kein Wohnort benannt}")}")
			self["registered"].setText(f"Registriert seit {post_dict.get("registered", "{unbekannt}").replace("Registriert: ", "")}")
			self["datum"].setText(f"Beitrag von {post_dict.get("postTime", "")} Uhr")
			self.content = f"{self.post_no}: {post_dict.get("fullContent", "{ohne Inhalt}")}"
			self.build_rows()
			self.show_rows(0)
			if self.images or self.files:
				callInThread(self.load_images)
			if self.videos:
				self.load_video_thumbs()
		self.ready = True

	def load_images(self):
		for index, url in enumerate(self.images):
			if self.closed:
				return
			file_path = self.find_post_image(url)
			if not file_path:
				err_msg, file_path = self.download_post_image(url)
				if err_msg:
					print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'loadImages': {url}: {err_msg}!")
			if file_path:
				callFromThread(self.media_loaded, "image", index, file_path)
		self.check_files()

	def check_files(self):  # which attachments are text files? (runs in the download thread)
		for index, entry in enumerate(self.files):
			if self.closed:
				return
			err_msg, data, _ = fparser.getPartialData(entry["url"], 4096)
			if err_msg:
				print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'checkFiles': {entry["url"]}: {err_msg}!")
			elif self.is_text(data):
				callFromThread(self.file_checked, index)

	def is_text(self, data):  # no NUL bytes and nearly only printable characters
		if not data or b"\x00" in data:
			return False
		text = data.decode("utf-8", errors="replace")
		printable = sum(1 for char in text if char.isprintable() or char in "\n\r\t")
		return printable >= len(text) * 0.95

	def file_checked(self, index):
		if not self.closed:
			self.text_files.add(index)
			self.relayout()

	def load_video_thumbs(self, index=0):  # one ffmpeg after the other, runs asynchronously in the main loop
		while index < len(self.videos) and not self.closed:
			file_path = self.find_video_thumb(self.videos[index])
			if not file_path:
				self.create_video_thumb(self.videos[index], boundFunction(self.video_thumb_created, index))
				return
			self.media_loaded("video", index, file_path)
			index += 1

	def video_thumb_created(self, index, err_msg, file_path):
		if self.closed:
			return
		if err_msg:
			print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'loadVideoThumbs': {self.videos[index]}: {err_msg}!")
		if file_path:
			self.media_loaded("video", index, file_path)
		self.load_video_thumbs(index + 1)

	def media_loaded(self, media_type, index, file_path):
		if self.closed:
			return
		(self.image_files if media_type == "image" else self.video_thumbs)[index] = file_path
		self.relayout()

	def relayout(self):  # rebuild the layout after new content was loaded, keeping position and selection
		top_row_data = self.rows[self.top_row][1] if self.rows else None  # keep the position: look for the current top line again
		top_row = self.top_row
		selected_target = self.targets[self.selected][1:3] if self.selected is not None else None
		self.build_rows()
		self.selected = next((index for index, target in enumerate(self.targets) if target[1:3] == selected_target), None)
		if top_row:
			top_row = next((index for index, row in enumerate(self.rows) if row[1] == top_row_data and index >= top_row - 5), top_row)
		self.show_rows(top_row)

	def measure_text(self, text):
		self["textarea"].setText(text)
		return self["textarea"].instance.calculateSize().height()

	def is_single_line(self, text):
		return self.measure_text(text) < self.line_height * 1.5

	def wrap_paragraph(self, paragraph):  # split a paragraph into the lines the label would show
		if self.is_single_line(paragraph):
			return [paragraph]
		lines, line = [], ""
		for word in paragraph.split(" "):
			candidate = f"{line} {word}" if line else word
			if self.is_single_line(candidate):
				line = candidate
				continue
			if line:
				lines.append(line)
			while not self.is_single_line(word):  # a single word wider than the text area (e.g. long URLs)
				low, high = 1, len(word)
				while low < high:  # find the longest fitting prefix
					middle = (low + high + 1) // 2
					if self.is_single_line(word[:middle]):
						low = middle
					else:
						high = middle - 1
				lines.append(word[:low])
				word = word[low:]
			line = word
		return lines + [line]

	def wrap_code(self, line):  # split a code line into the lines the label would show, keeping all spaces
		line = f"{self.CODEINDENT}{line.replace(chr(9), "    ")}"
		lines = []
		while not self.is_single_line(line):
			low, high = 1, len(line)
			while low < high:  # find the longest fitting prefix
				middle = (low + high + 1) // 2
				if self.is_single_line(line[:middle]):
					low = middle
				else:
					high = middle - 1
			lines.append(line[:low])
			line = f"{self.CODEINDENT}{line[low:]}"
		return lines + [line]

	def build_rows(self):  # convert the content into rows of text lines, code lines and images for scrolling
		area_size = self["textarea"].instance.size()
		area_width, area_height = area_size.width(), area_size.height()
		self.line_height = self.measure_text("X\nX") - self.measure_text("X")  # distance between two lines of the label
		self.rows = []
		text = ""

		def add_text(text):
			text = sub(r"\\(?=[ntrcC])", lambda match: "\\\u200b", text)  # a zero width space keeps eLabel from interpreting e.g. '\\n' of the text
			text = sub(r"\[(Link|Bild|Video|Datei) (\d+)\]", "[\\1\u00a0\\2]", text)
			for paragraph in text.strip("\n").split("\n"):
				if paragraph.startswith(fpglobals.CODEHEAD):
					self.rows.append(("codehead", paragraph[1:], self.line_height))
				elif paragraph.startswith(fpglobals.CODELINE):
					for line in self.wrap_code(paragraph[1:]):
						self.rows.append(("code", line, self.line_height))
				else:
					for line in self.wrap_paragraph(paragraph):
						self.rows.append(("text", line, self.line_height))

		content = sub(r" ?\[Datei (\d+)\]", lambda match: match.group(0) if int(match.group(1)) - 1 in self.text_files else "", self.content)  # only text files can be shown
		parts = split(r"\[(Bild|Video) (\d+)\]", content)  # [text, kind, number, text, kind, number, ...]
		text = parts[0]
		for part_no in range(1, len(parts), 3):  # loaded images & video thumbnails become their own row, otherwise the marker remains in the text
			kind, number = parts[part_no], parts[part_no + 1]
			media_type, index = "image" if kind == "Bild" else "video", int(number) - 1
			width, height = self.get_image_size((self.image_files if media_type == "image" else self.video_thumbs).get(index, ""))
			if width and height:
				add_text(text)
				text = ""
				scale = min(1.0, area_width / width, (area_height * self.MAXIMAGEHEIGHT - self.BLOCKGAP) / height)
				width, height = max(1, int(width * scale)), max(1, int(height * scale))
				self.rows.append(("pic", (media_type, index, width, height), height + self.BLOCKGAP))
			else:
				text += f"[{kind} {number}]"
			text += parts[part_no + 2]
		add_text(text)
		self.targets = []
		for row_no, (row_type, data, height) in enumerate(self.rows):
			if row_type == "pic":
				self.targets.append((row_no, data[0], data[1], 0))
			elif row_type == "text":
				for occurrence, match in enumerate(self.MARKER.finditer(data)):
					target_type = {"Bild": "image", "Video": "video", "Datei": "file"}.get(match.group(1), "link")
					self.targets.append((row_no, target_type, int(match.group(2)) - 1, occurrence))

	def visible_targets(self):
		last_row = self.top_row + self.visible_rows(self.top_row)
		return [index for index, target in enumerate(self.targets) if self.top_row <= target[0] < last_row]

	def colorize_line(self, row_no, text):  # links/images in the text get colored, the selected one highlighted
		selected = self.targets[self.selected] if self.selected is not None else None
		occurrence = -1

		def color(match):
			nonlocal occurrence
			occurrence += 1
			is_selected = selected and selected[0] == row_no and selected[3] == occurrence
			return f"{self.COLORSELECTED if is_selected else self.COLORLINK}{match.group(0)}{self.COLORRESET}"

		return self.MARKER.sub(color, text)

	def format_row(self, row_no, row_type, text):
		if row_type == "code":
			return f"{self.COLORCODE}{text}{self.COLORRESET}"
		if row_type == "codehead":
			return f"{self.COLORCODEHEAD}{text}{self.COLORRESET}"
		return self.colorize_line(row_no, text)

	def visible_rows(self, top_row):  # number of rows which fit completely into the text area, starting at 'topRow'
		area_height = self["textarea"].instance.size().height()
		used, count = 0, 0
		for row in self.rows[top_row:]:
			if used + row[2] > area_height:
				break
			used += row[2]
			count += 1
		return max(1, count)

	def max_top_row(self):
		row, used = len(self.rows), 0
		area_height = self["textarea"].instance.size().height()
		while row > 0 and used + self.rows[row - 1][2] <= area_height:
			row -= 1
			used += self.rows[row][2]
		return min(row, max(0, len(self.rows) - 1))

	def show_rows(self, top_row, select_last=False):
		self.top_row = max(0, min(top_row, self.max_top_row()))
		visible = self.visible_targets()
		if self.selected not in visible:  # the selection follows the scrolling
			if visible:
				self.selected = visible[-1] if select_last else visible[0]
			else:
				self.selected = None
		selected_row = self.targets[self.selected][0] if self.selected is not None else -1
		area_pos = self["textarea"].instance.position()
		area_size = self["textarea"].instance.size()
		for widget_no in range(self.TEXTWIDGETS):
			self[f"text{widget_no}"].hide()
		for widget_no in range(self.PICWIDGETS):
			self[f"pic{widget_no}"].hide()
			self[f"vidlabel{widget_no}"].hide()
		self["picframe"].hide()
		for widget_no in range(self.CODEWIDGETS):
			self[f"codebg{widget_no}"].hide()
		text_no, pic_no, code_no, pos_y, lines, code_start = 0, 0, 0, 0, [], -1

		def flush_code():  # background of a code block (or of its visible part)
			nonlocal code_no, code_start
			if code_start != -1 and code_no < self.CODEWIDGETS:
				widget = self[f"codebg{code_no}"]
				code_no += 1
				widget.instance.resize(eSize(area_size.width() + self.BLOCKGAP, pos_y - code_start + self.BLOCKGAP // 2))
				widget.instance.move(ePoint(area_pos.x() - self.BLOCKGAP // 2, area_pos.y() + code_start))
				widget.show()
			code_start = -1

		def flush_text():  # consecutive text lines share one label
			nonlocal text_no, lines
			if lines and text_no < self.TEXTWIDGETS:
				widget = self[f"text{text_no}"]
				text_no += 1
				widget.setText("\n".join(self.format_row(row_no, row_type, line) for row_no, row_type, line in lines))
				widget.instance.resize(eSize(area_size.width(), (len(lines) + 1) * self.line_height))
				widget.instance.move(ePoint(area_pos.x(), area_pos.y() + pos_y - len(lines) * self.line_height))
				widget.show()
			lines = []

		for row_no in range(self.top_row, self.top_row + self.visible_rows(self.top_row)):
			row_type, data, height = self.rows[row_no]
			if row_type in ("code", "codehead"):
				if code_start == -1 or row_type == "codehead":
					flush_code()
					code_start = pos_y
			elif code_start != -1:
				flush_code()
			if row_type != "pic":
				lines.append((row_no, row_type, data))
			else:
				flush_text()
				media_type, media_index, width, pic_height = data
				pixmap = self.get_scaled_pixmap(media_type, media_index, width, pic_height)
				if pixmap and pic_no < self.PICWIDGETS:
					widget = self[f"pic{pic_no}"]
					widget.instance.resize(eSize(width, pic_height))
					widget.instance.move(ePoint(area_pos.x(), area_pos.y() + pos_y + self.BLOCKGAP // 2))
					widget.instance.setPixmap(pixmap)
					widget.show()
					if media_type == "video":  # label on the thumbnail
						label = self[f"vidlabel{pic_no}"]
						label.setText(f"\u25b6 Video {media_index + 1}")
						label_height = label.instance.size().height()
						label.instance.move(ePoint(area_pos.x() + self.BLOCKGAP, area_pos.y() + pos_y + self.BLOCKGAP // 2 + pic_height - label_height - self.BLOCKGAP))
						label.show()
					pic_no += 1
					if row_no == selected_row:
						frame = self.BLOCKGAP // 2
						self["picframe"].instance.resize(eSize(width + 2 * frame, pic_height + 2 * frame))
						self["picframe"].instance.move(ePoint(area_pos.x() - frame, area_pos.y() + pos_y))
						self["picframe"].show()
			pos_y += height
		flush_text()
		flush_code()
		self.update_scrollbar()

	def update_scrollbar(self):
		area_height = self["textarea"].instance.size().height()
		total_height = sum(row[2] for row in self.rows)
		if total_height <= area_height:
			self["scrollbar"].hide()
			self["scrollthumb"].hide()
			return
		bar_pos = self["scrollbar"].instance.position()
		thumb_width = self["scrollthumb"].instance.size().width()
		offset = sum(row[2] for row in self.rows[:self.top_row])
		thumb_height = max(10, area_height * area_height // total_height)
		thumb_pos = min(area_height - thumb_height, offset * area_height // total_height)
		self["scrollthumb"].instance.resize(eSize(thumb_width, thumb_height))
		self["scrollthumb"].instance.move(ePoint(self["scrollthumb"].instance.position().x(), bar_pos.y() + thumb_pos))
		self["scrollbar"].show()
		self["scrollthumb"].show()

	def get_scaled_pixmap(self, media_type, index, width, height):
		key = (media_type, index, width, height)
		if key not in self.pixmap_cache:
			file_path = (self.image_files if media_type == "image" else self.video_thumbs).get(index, "")
			self.pixmap_cache[key] = self.load_scaled_pixmap(file_path, width, height)
		return self.pixmap_cache[key]

	def handle_avatar_show(self, widget, url, file_path):
		self.download_avatar(url, file_path)
		self.show_pic(widget, file_path)

	def handle_icon(self, widget, icon_url, callback=None):
		icon_pix = None
		if icon_url:
			if icon_url.startswith("./"):  # in case it's an plugin icon
				file_path = join(atvglobals.AVATAR_PATH, icon_url.replace("./", ""))
			else:
				file_name = f"{icon_url[icon_url.rfind("/") + 1:]}"
				file_path = join(atvglobals.AVATAR_PATH, file_name)
			if file_path and exists(file_path):
				icon_pix = LoadPixmap(cached=True, path=file_path)
				self.show_pic(widget, file_path)
			elif callback:
					callInThread(callback, widget, icon_url, file_path)
		return icon_pix

	def handle_icon_show(self, widget, url, file_path):
		self.download_icon(url, file_path)
		self.show_pic(widget, file_path)

	def download_icon(self, url, file_path):
		err_msg, binary_data = fparser.getBinaryData(url)
		if err_msg:
			print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'downloadIcon': {err_msg}!")
			err_text = f"Der OpenA.TV Server ist zur Zeit nicht erreichbar.\n{err_msg}"
			self.session.open(MessageBox, err_text, MessageBox.TYPE_INFO, timeout=30, close_on_any_key=True)
			return
		if binary_data:
			try:
				with open(file_path, "wb") as f:
					f.write(binary_data)
			except OSError as err_msg:
				print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'downloadIcon': {err_msg}!")
				self.session.open(MessageBox, err_msg, MessageBox.TYPE_INFO, timeout=30, close_on_any_key=True)
		file_parts = file_path.split(".")
		extension = {0: "png", 1: "jpg", 3: "gif", 4: "svg", 5: "webp"}.get(detectImageType(file_path), file_parts[1])
		if extension != file_parts[1]:  # Some avatars could be incorrectly listed in 'url' as .GIF although they are .JPG or .PNG
			new_fname = f"{file_parts[0]}.{extension}"
			rename(file_path, new_fname)  # rename with correct extension

	def get_media(self):  # images and videos in the order of the post: [("image"|"video", url), ...]
		order = []
		for _, target_type, index, _ in self.targets:
			if target_type in ("image", "video") and (target_type, index) not in order:
				order.append((target_type, index))
		order += [("image", index) for index in range(len(self.images)) if ("image", index) not in order]
		order += [("video", index) for index in range(len(self.videos)) if ("video", index) not in order]
		return order, [(target_type, self.images[index] if target_type == "image" else self.videos[index]) for target_type, index in order]

	def open_media(self, target_type="", index=-1):  # media viewer, starts with the given image/video, otherwise with the first one
		order, media = self.get_media()
		if media:
			self.session.open(ATVReaderImage, media, order.index((target_type, index)) if (target_type, index) in order else 0, self.thread_title)

	def key_green(self):
		if self.ready:
			selected = self.targets[self.selected] if self.selected is not None else ("", "", -1)
			self.open_media(selected[1], selected[2])

	def key_ok(self):
		if self.ready and self.selected is not None:
			self.open_target(*self.targets[self.selected][1:3])

	def open_target(self, target_type, index):
		if target_type == "image":
			self.open_media(target_type, index)
			return
		if target_type == "video":
			self.play_video(self.videos[index], self.thread_title, f"Video {index + 1}")
			return
		if target_type == "file":
			self["headline"].setText("")  # 'bitte warten...' is shown at the same position
			self["waiting"].startBlinking()
			self["waiting"].show()
			callInThread(self.download_text_file, self.files[index])
			return
		link = self.links[index]
		if link["type"] == "post":
			self.session.openWithCallback(self.key_link_cb, ATVReaderPost, "", link["target"], self.fav_menu, self.thread_links)
		else:
			self.session.openWithCallback(self.key_link_cb, ATVReaderMain, thread_links=self.thread_links, favlink=link["target"], fav_menu=True)

	def download_text_file(self, entry):  # max. 8 MiB, saved as UTF-8 with its real name for the title of the log viewer
		err_msg, data, complete = fparser.getPartialData(entry["url"], self.MAXTEXTFILE)
		file_path = ""
		if not err_msg and data:
			text = data.decode("utf-8", errors="replace")
			if not complete:
				text = text[:text.rfind("\n") + 1] if "\n" in text else text
				text += f"\n--- Datei nach {self.MAXTEXTFILE // 1024 // 1024} MiB abgeschnitten, der Rest wird nicht angezeigt ---\n"
			name = entry["name"].replace("/", "_").strip() or "datei.txt"
			file_path = join(atvglobals.IMAGE_PATH, "files", self.cache_name(entry["url"]), name)
			try:
				makedirs(dirname(file_path), mode=0o700, exist_ok=True)
				with open(file_path, "w", encoding="utf-8") as f:
					f.write(text)
			except OSError as error:
				err_msg, file_path = str(error), ""
		callFromThread(self.text_file_loaded, err_msg, file_path)

	def text_file_loaded(self, err_msg, file_path):
		if self.closed:
			return
		self["waiting"].stopBlinking()
		self["headline"].setText(f"THEMA: {self.thread_title}")
		if file_path:
			self.session.open(LogManagerViewLog, file_path)
		else:
			self.session.open(MessageBox, f"Die Datei konnte nicht geladen werden:\n{err_msg}", type=MessageBox.TYPE_ERROR, timeout=5, close_on_any_key=True)

	def key_link_cb(self, home=False):
		if home:
			self.close(True)

	def key_yellow(self):
		if self.fav_menu:
			self.session.open(MessageBox, "Dieses Fenster wurde bereits als Favorit geöffnet!\nUm auf die Favoritenliste zurückzukommen, bitte 2x 'Verlassen/Exit' drücken!\n", type=MessageBox.TYPE_INFO, timeout=5, close_on_any_key=True)
		else:
			self.session.openWithCallback(self.key_link_cb, ATVReaderFav, self.thread_links)

	def key_red(self):
		favname = f"BEITRAG {self.post_no} von '{self.user_name}' in '{self.thread_title}'"
		favlink = fparser.createPostUrl(self.post_id)
		if self.favorite_exists(self.session, favname, favlink):
			self.session.open(MessageBox, f"ABBRUCH!\n\n'{favname}'\n\nist bereits in den Favoriten vorhanden.\n", type=MessageBox.TYPE_ERROR, timeout=5, close_on_any_key=True)
		else:
			self.session.openWithCallback(boundFunction(self.key_red_cb, favname, favlink), MessageBox, f"'{favname}'\n\nzu den Favoriten hinzufügen?\n", MessageBox.TYPE_YESNO, timeout=30)

	def key_blue(self):
		self.close(True)

	def key_red_cb(self, favname, favlink, answer):
		if answer is True:
			self.write_favorite(self.session, favname, favlink)

	def key_down(self):
		if self.ready:
			if self.selected is not None and self.selected + 1 in self.visible_targets():
				self.selected += 1
				self.show_rows(self.top_row)
			else:
				self.show_rows(self.top_row + 1)

	def key_up(self):
		if self.ready:
			if self.selected is not None and self.selected - 1 in self.visible_targets():
				self.selected -= 1
				self.show_rows(self.top_row)
			else:
				self.show_rows(self.top_row - 1, select_last=True)

	def key_page_down(self):
		if self.ready:
			self.show_rows(self.top_row + self.visible_rows(self.top_row))

	def key_page_up(self):
		if self.ready:
			row, used = self.top_row, 0
			area_height = self["textarea"].instance.size().height()
			while row > 0 and used + self.rows[row - 1][2] <= area_height:
				row -= 1
				used += self.rows[row][2]
			self.show_rows(row if row < self.top_row else self.top_row - 1, select_last=True)

	def key_exit(self):
		if self.ready:  # wait on thread was finished
			self.close()


class ATVReaderImage(ATVHelper):
	skin = """
	<screen name="ATVReaderImage" position="center,center" size="1233,680" backgroundColor="#1A0F0F0F" resolution="1280,720" title=" ">
		<ePixmap position="10,10" size="300,50" pixmap="{iconspath}/openATV.png" alphatest="blend" scaleFlags="1" zPosition="1" />
		<widget source="version" render="Label" position="290,36" size="43,21" font="Regular;16" halign="left" valign="center" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="headline" render="Label" position="330,28" size="630,30" font="Regular;24" halign="left" valign="center" wrap="ellipsis" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget name="waiting" position="340,29" size="750,30" font="Regular;20" halign="left" valign="bottom" backgroundColor="#1A0F0F0F" transparent="1" zPosition="2" />
		<eLabel position="13,66" size="1200,1" backgroundColor="#00C5C5C5" zPosition="1" />
		<widget name="picture" position="13,72" size="1200,552" alphatest="blend" scaleFlags="1" transparent="1" zPosition="1" />
		<widget source="picinfo" render="Label" position="13,300" size="1200,90" font="Regular;22" halign="center" valign="center" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" zPosition="2" />
		<eLabel position="13,630" size="1200,1" backgroundColor="#00C5C5C5" zPosition="1" />
		<widget source="key_page" render="Label" position="913,636" size="300,38" font="Regular;18" halign="right" valign="center" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
	</screen>"""

	def __init__(self, session, media, index=0, title=""):  # media: [("image"|"video", url), ...]
		self.skin = self.skin.replace(atvglobals.PLACE_HOLDER, atvglobals.ICONS_PATH)
		Screen.__init__(self, session)
		self.media = media
		self.index = index
		self.media_title = title
		self["waiting"] = BlinkingLabel(atvglobals.PLEASE_WAIT)
		self["version"] = StaticText(atvglobals.VERSION)
		for widget in ["headline", "picinfo"]:
			self[widget] = StaticText()
		self["key_page"] = StaticText("links/rechts: zurück/vor" if len(media) > 1 else "")
		self["picture"] = Pixmap()
		self.area = None
		self.closed = False
		self["actions"] = ActionMap([
			"OkCancelActions",
			"DirectionActions"], {
				"ok": self.key_ok,
				"cancel": self.close,
				"left": self.prev_image,
				"up": self.prev_image,
				"right": self.next_image,
				"down": self.next_image
		}, -1)
		self.onLayoutFinish.append(self.show_image)
		self.onClose.append(self.set_closed)

	def set_closed(self):
		self.closed = True

	def media_number(self):  # e.g. 2 for the second video, counted separately for images and videos
		media_type = self.media[self.index][0]
		return sum(1 for entry in self.media[:self.index + 1] if entry[0] == media_type)

	def show_image(self):
		media_type, url = self.media[self.index]
		name = f"{"Video" if media_type == "video" else "Bild"} {self.media_number()}"
		mixed = len({entry[0] for entry in self.media}) > 1
		self["headline"].setText(f"{name} ({self.index + 1} von {len(self.media)})" if mixed else f"{name} von {len(self.media)}")
		self["picinfo"].setText("")
		self["picture"].hide()
		if media_type == "video":
			self["waiting"].stopBlinking()
			thumb_path = self.find_video_thumb(url)
			if thumb_path:
				self["headline"].setText(f"{self["headline"].getText()}  -  OK: Video abspielen")
				self.display_image(thumb_path)
			else:
				self["picinfo"].setText(f"{name}\n\nOK: Video abspielen")
			return
		file_path = self.find_post_image(url)
		if file_path:
			self["waiting"].stopBlinking()
			self.display_image(file_path)
		else:
			self["waiting"].startBlinking()
			self["waiting"].show()
			callInThread(self.download_image, self.index, url)

	def download_image(self, index, url):
		err_msg, file_path = self.download_post_image(url)
		callFromThread(self.image_loaded, index, err_msg, file_path)

	def image_loaded(self, index, err_msg, file_path):
		if self.closed or index != self.index:  # screen closed or user has already switched to another image
			return
		self["waiting"].stopBlinking()
		if file_path:
			self.display_image(file_path)
		else:
			print(f"[{atvglobals.MODULE_NAME}] ERROR in module 'downloadImage': {err_msg}!")
			self["picinfo"].setText(f"Das Bild konnte nicht geladen werden:\n{err_msg}")

	def display_image(self, file_path):  # scale the image to fit into the picture area (max. twice its size) and center it
		widget = self["picture"]
		if not self.area:  # the widget gets moved & resized, so remember its skin geometry
			pos, size = widget.instance.position(), widget.instance.size()
			self.area = (pos.x(), pos.y(), size.width(), size.height())
		area_x, area_y, area_width, area_height = self.area
		width, height = self.get_image_size(file_path)
		pixmap = None
		if width and height:
			scale = min(2.0, area_width / width, area_height / height)
			width, height = max(1, int(width * scale)), max(1, int(height * scale))
			pixmap = self.load_scaled_pixmap(file_path, width, height)
		if pixmap:
			widget.instance.resize(eSize(width, height))
			widget.instance.move(ePoint(area_x + (area_width - width) // 2, area_y + (area_height - height) // 2))
			widget.instance.setPixmap(pixmap)
			widget.show()
		else:  # e.g. SVG: let enigma2 load and scale it
			widget.instance.resize(eSize(area_width, area_height))
			widget.instance.move(ePoint(area_x, area_y))
			self.show_pic(widget, file_path)

	def key_ok(self):
		media_type, url = self.media[self.index]
		if media_type == "video":
			self.play_video(url, self.media_title, f"Video {self.media_number()}")
		else:
			self.close()

	def prev_image(self):
		if len(self.media) > 1:
			self.index = (self.index - 1) % len(self.media)
			self.show_image()

	def next_image(self):
		if len(self.media) > 1:
			self.index = (self.index + 1) % len(self.media)
			self.show_image()


class ATVReaderMain(ATVHelper):
	skin = """
	<screen name="ATVReaderMain" position="center,center" size="1233,680" backgroundColor="#1A0F0F0F" resolution="1280,720" title=" ">
		<ePixmap position="10,10" size="300,50" pixmap="{iconspath}/openATV.png" alphatest="blend" scaleFlags="1" zPosition="1" />
		<widget source="version" render="Label" position="290,36" size="43,21" font="Regular;16" halign="left" valign="center" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="headline" render="Label" position="330,0" size="630,60" font="Regular;24" halign="left" valign="bottom" wrap="1" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget name="waiting" position="340,29" size="750,30" font="Regular;20" halign="left" valign="bottom" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="global.CurrentTime" render="Label" position="1080,6" size="130,40" font="Regular;30" noWrap="1" halign="right" valign="top" foregroundColor="#00FFFFFF" backgroundColor="#1A0F0F0F" transparent="1">
			<convert type="ClockToText">Default</convert>
		</widget>
		<widget source="global.CurrentTime" render="Label" position="940,10" size="140,26" font="Regular;20" noWrap="1" halign="right" valign="bottom" foregroundColor="#00FFFFFF" backgroundColor="#1A0F0F0F" transparent="1">
			<convert type="ClockToText">Format:%A</convert>
		</widget>
		<widget source="global.CurrentTime" render="Label" position="940,34" size="140,26" font="Regular;20" noWrap="1" halign="right" valign="bottom" foregroundColor="#00FFFFFF" backgroundColor="#1A0F0F0F" transparent="1">
			<convert type="ClockToText">Format:%e. %B</convert>
		</widget>
		<widget source="pagecount" render="Label" position="1080,36" size="130,26" font="Regular;16" halign="right" valign="center" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1" />
		<widget source="menu" render="Listbox" position="13,66" size="1200,560" scrollbarMode="showOnDemand" backgroundColor="#1A0F0F0F" transparent="1" zPosition="1">
			<convert type="TemplatedMultiContent">
				{"templates":
					{"default": (80,[ # index
						MultiContentEntryRectangle(pos=(0,0), size=(1200,1), backgroundColor=0x00C5C5C5, backgroundColorSelected=0x00C5C5C5), # line separator
						MultiContentEntryText(pos=(6,2), size=(914,34), font=0, color="grey", color_sel="white", flags=RT_HALIGN_LEFT|RT_ELLIPSIS, text=0),  # theme
						MultiContentEntryText(pos=(6,28), size=(914,32), font=1, color=0x003ca2c6, color_sel=0x00a6a6a6, flags=RT_HALIGN_LEFT, text=1),  # creation
						MultiContentEntryText(pos=(6,52), size=(914,32), font=1, color=0x003ca2c6, color_sel=0x00a6a6a6, flags=RT_HALIGN_LEFT, text=2),  # forum
						MultiContentEntryText(pos=(922,2), size=(260,30), font=2, color=0x005fb300, color_sel=0x0088ff00, flags=RT_HALIGN_RIGHT, text=3),  # postTime
						MultiContentEntryText(pos=(922,24), size=(260,34), font=0, color=0x00b2b300, color_sel=0x00ffff00, flags=RT_HALIGN_RIGHT, text=4),  # user
						MultiContentEntryText(pos=(922,54), size=(260,30), font=2, color=0x003ca2c6, color_sel=0x0092cbdf, flags=RT_HALIGN_RIGHT, text=5)  # statistic
						]),
						"thread": (93,[
						MultiContentEntryRectangle(pos=(0,0), size=(1200,1), backgroundColor=0x00C5C5C5, backgroundColorSelected=0x00C5C5C5), # line separator
						MultiContentEntryPixmapAlphaBlend(pos=(6,2), size=(70,70), flags=BT_HALIGN_LEFT|BT_VALIGN_CENTER|BT_SCALE|BT_KEEP_ASPECT_RATIO, png=5),  # avatar
						MultiContentEntryPixmapAlphaBlend(pos=(9,72), size=(64,16), png=6, flags=BT_SCALE),  # online
						MultiContentEntryText(pos=(86,6), size=(930,80), font=1, color=0x003ca2c6, color_sel=0x0092cbdf, flags=RT_HALIGN_LEFT|RT_WRAP, text=0), # description
						MultiContentEntryText(pos=(1022,6), size=(160,30), font=2, color=0x005fb300, color_sel=0x0088ff00, flags=RT_HALIGN_RIGHT, text=1),  # postTime
						MultiContentEntryText(pos=(1022,30), size=(160,34), font=0, color=0x00b2b300, color_sel=0x00ffff00, flags=RT_HALIGN_RIGHT, text=2),  # user
						MultiContentEntryText(pos=(1022,60), size=(160,30), font=2, color=0x003ca2c6, color_sel=0x0092cbdf, flags=RT_HALIGN_RIGHT, text=3)  # postcount
						])
					},
				"fonts": [gFont("Regular",22), gFont("Regular",20), gFont("Regular",18)]
				}
			</convert>
		</widget>
		<eLabel position="13,630" size="1200,1" backgroundColor="#00C5C5C5" zPosition="1" />
		<eLabel name="button_red" position="14,636" size="10,38" backgroundColor="#00821c17,#00fe0000,vertical" zPosition="1" />
		<eLabel name="button_green" position="224,636" size="10,38" backgroundColor="#00006600,#0024a424,vertical" zPosition="1" />
		<eLabel name="button_yellow" position="434,636" size="10,38" backgroundColor="#007a6213,#00e6c619,vertical" zPosition="1" />
		<eLabel name="button_blue" position="644,636" size="10,38" backgroundColor="#101093,#4040ff,vertical" zPosition="1" />
		<widget source="key_red" render="Label" position="36,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_green" render="Label" position="246,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_yellow" render="Label" position="456,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget source="key_blue" render="Label" position="666,636" size="180,38" zPosition="1" valign="center" font="Regular;18" halign="left" foregroundColor="#00b3b3b3" backgroundColor="#1A0F0F0F" transparent="1" />
		<widget name="button_page" position="823,646" size="43,20" alphatest="blend" scaleFlags="1" zPosition="1" />
		<widget source="key_page" render="Label" position="873,636" size="200,38" font="Regular;18" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" halign="left" valign="center" />
		<widget name="button_keypad" position="1026,643" size="35,25" alphatest="blend" scaleFlags="1" zPosition="1" />
		<widget source="key_keypad" render="Label" position="1066,636" size="200,38" font="Regular;18" foregroundColor="grey" backgroundColor="#1A0F0F0F" transparent="1" halign="left" valign="center" />
	</screen>"""

	def __init__(self, session, thread_links=None, favlink="", fav_menu=False):
		self.skin = self.skin.replace(atvglobals.PLACE_HOLDER, atvglobals.ICONS_PATH)
		Screen.__init__(self, session)
		self.thread_links = thread_links or []  # required when called by ATVReaderFav
		self.favlink = favlink
		self.fav_menu = fav_menu
		self.ready = False
		self.thread_link, self.old_thread_link = "", ""
		self.curr_page, self.max_pages = 1, 1
		self.oldmenuindex, self.menuindex, self.threadindex = 0, 0, 0
		self.post_list, self.main_texts, self.thread_texts = [], [], []
		self.menu_pics, self.thread_pics, self.avatar_dl_list = [], [], []
		self.skin_lock = Lock()  # avatar download threads and page loads update the list concurrently
		self.curr_mode = "menu"
		self["version"] = StaticText(atvglobals.VERSION)
		self["waiting"] = BlinkingLabel(atvglobals.PLEASE_WAIT)
		self["waiting"].startBlinking()
		self["waiting"].show()
		for widget in ["headline", "key_yellow", "key_blue", "pagecount", "key_page", "key_keypad"]:
			self[widget] = StaticText()
		for widget in ["button_page", "button_keypad"]:
			self[widget] = Pixmap()
			self[widget].hide()
		self["key_red"] = StaticText("Favorit hinzufügen")
		self["key_green"] = StaticText("Aktualisieren")
		self["menu"] = List([])
		self["NumberActions"] = NumberActionMap([
			"NumberActions",
			"WizardActions",
			"ChannelSelectBaseActions",
			"PreviousNextActions",
			"ColorActions"], {
				"ok": self.key_ok,
				"back": self.key_exit,
				"red": self.key_red,
				"green": self.key_green,
				"yellow": self.key_yellow,
				"blue": self.key_blue,
				"up": self.key_up,
				"down": self.key_down,
				"right": self.key_page_down,
				"left": self.key_page_up,
				"nextBouquet": self.prev_page,
				"prevBouquet": self.next_page,
				"previous": self.prev_page,
				"next": self.next_page,
				"0": self.goto_page,
				"1": self.goto_page,
				"2": self.goto_page,
				"3": self.goto_page,
				"4": self.goto_page,
				"5": self.goto_page,
				"6": self.goto_page,
				"7": self.goto_page,
				"8": self.goto_page,
				"9": self.goto_page
			}, -1)
		self.check_files()
		status_file = self.get_iconpath("online")
		self.online = LoadPixmap(cached=True, path=status_file) if exists(status_file) else None
		status_file = self.get_iconpath("offline")
		self.offline = LoadPixmap(cached=True, path=status_file) if exists(status_file) else None
		copy2(join(atvglobals.ICONS_PATH, "user_stat.png"), atvglobals.AVATAR_PATH)
		copy2(join(atvglobals.ICONS_PATH, "unknown.png"), atvglobals.AVATAR_PATH)
		self.onLayoutFinish.append(self.layout_finished)

	def layout_finished(self):
		err_msg = fparser.checkServerStatus()
		if err_msg:
			self.terminate_timer = eTimer()  # delayed in order to avoid E2 modal open screen error
			self.terminate_timer.callback.append(boundFunction(self.terminate_plugin, err_msg))
			self.terminate_timer.start(200, True)
		else:
			self.show_pic(self["button_page"], self.get_iconpath("key_updown"), show=False)
			self.show_pic(self["button_keypad"], self.get_iconpath("keypad"), show=False)
			self.update_yellow_button()
			if self.favlink or self.thread_link and self.thread_links:
				callInThread(self.make_thread, self.display_html_error)
			else:
				callInThread(self.make_latest, self.display_html_error)

	def terminate_plugin(self, err_msg):
		self.display_html_error(err_msg)
		self.key_exit()

	def display_html_error(self, err_msg=""):
		if err_msg:
			self.session.open(MessageBox, f"Fehler beim Zugriff auf die Forumsseite:\n\n{err_msg}\n\n", type=MessageBox.TYPE_ERROR, timeout=5, close_on_any_key=True)

	def make_latest(self, error_call_back, index=None):
		self["menu"].style = "default"
		self["menu"].updateList([])
		self["waiting"].setText(atvglobals.PLEASE_WAIT)
		self["waiting"].startBlinking()
		self["waiting"].show()
		self["headline"].setText("")
		self["pagecount"].setText("")
		self["key_blue"].setText("")
		self.curr_mode = "menu"
		self.oldmenuindex = 0
		self.menu_pics = []
		self.main_texts = []
		self.thread_links = []
		self.thread_link = ""
		self.ready = False
		user_list = []
		for start_page in range(5):  # load the first five pages only
			err_msg, latest_dict = fparser.parseLatest(int(start_page * atvglobals.POSTSPERMAIN))
			if err_msg:
				error_call_back(err_msg=err_msg)
			for post in latest_dict.get("threads", []):
				user_name = post.get("userName", "")
				if user_name not in user_list:
					user_list.append(user_name)
				title = post.get("title", "")
				source_line = post.get("sourceLine", "") or "neues Thema erstellt"
				if "» in" in source_line:
					creation, forum = source_line.split("» in")
					forum = f"in {forum}"
				else:
					creation, forum = "", ""
				latest_line = post.get("latestLine", "")
				post_time = latest_line[latest_line.find("« ") + 2:] or "{kein Datum}"
				views, posts = post.get("views", ""), post.get("posts", "")
				stats = f"{views}, {posts}"
				posts_int = posts.replace(" Antworten", "")
				posts_int = int(posts_int) if posts_int.isdigit() else 0
				thread_id = post.get("threadId", "")
				self.main_texts.append([title, creation, forum, post_time, user_name, stats])
				self.menu_pics.append([None, False])  # 'avatar' and 'online' are not available on starting page
				start_page = posts_int // atvglobals.POSTSPERTHREAD * atvglobals.POSTSPERTHREAD
				self.thread_links.append(fparser.createThreadUrl(thread_id, start_page if thread_id else 0))
				self.update_skin()
		user_list = ", ".join(user_list)
		user_list = f"{user_list[:200]}…" if len(user_list) > 200 or user_list.endswith(",") else user_list
		self.main_texts.append(["beteiligte Benutzer", user_list, "", "", "", ""])
		self.menu_pics.append(["./user_stat.png", False])
		self["waiting"].stopBlinking()
		self["headline"].setText("aktuelle Themen")
		self.ready = True
		self.update_skin()
		if index:
			self["menu"].setCurrentIndex(index)

	def make_thread(self, error_call_back, index=None, movetoend=False):
		self.curr_mode = "thread"
		self["menu"].style = "thread"
		self["menu"].updateList([])
		self["waiting"].setText(atvglobals.PLEASE_WAIT)
		self["waiting"].startBlinking()
		self["waiting"].show()
		self["headline"].setText("")
		self["key_blue"].setText("Startmenu")
		with self.skin_lock:
			self.post_list, self.thread_pics, self.thread_texts = [], [], []
		self.ready = False
		err_msg, thread_dict = fparser.parseThread(threadUrl=self.favlink if self.favlink else self.thread_link)
		if err_msg:
			error_call_back(err_msg=err_msg)
		thread_title = thread_dict.get("threadTitle", "{kein Titel gefunden}")
		self.curr_page, self.max_pages = thread_dict.get("currPage", 1), thread_dict.get("maxPages", 1)
		thread_id = thread_dict.get("threadId")
		if thread_id:  # keep the link of the current page, so paging & refresh also work for favorites and linked threads
			self.thread_link = fparser.createThreadUrl(thread_id, (self.curr_page - 1) * atvglobals.POSTSPERTHREAD)
		self["waiting"].stopBlinking()
		self["headline"].setText(f"THEMA: {thread_title}")
		self["pagecount"].setText(f"Seite {self.curr_page} von {self.max_pages}")
		# build the lists locally first: avatar download threads call 'updateSkin' meanwhile and must never see half-filled lists
		post_list, thread_pics, thread_texts, avatar_urls = [], [], [], []
		for post in thread_dict.get("posts", []):
			post_id, post_no, online = post.get("postId", ""), post.get("postNumber", ""), post.get("online", "")
			avatar_url = post.get("avatarUrl", "")
			avatar_urls.append(avatar_url)
			user_name = post.get("userName", "")
			if "gelöschter benutzer" in user_name.lower():
				user_name = "{gelöscht}"
			post_cnt = post.get("postsCounter", "0")
			post_time = post.get("postTime", "{kein Datum/Uhrzeit}")
			short_cont = post.get("shortContent", "")
			short_cont = f"{post_no}: {short_cont[:280]}{short_cont[280:short_cont.find(" ", 280)]}…" if len(short_cont) > 280 else f"{post_no}: {short_cont}"
			thread_texts.append([short_cont, post_time, user_name, post_cnt])
			thread_pics.append([avatar_url, online])
			post_list.append((thread_title, post_id, post_no, avatar_url, online, user_name))
		user_list = ", ".join(thread_dict.get("user", []))
		user_list = f"beteiligte Benutzer\n{user_list[:200]}…" if len(user_list) > 200 or user_list.endswith(",") else f"beteiligte Benutzer\n{user_list}"
		thread_texts.append([user_list, "", "", ""])
		thread_pics.append(["./user_stat.png", False])
		with self.skin_lock:
			self.post_list, self.thread_pics, self.thread_texts = post_list, thread_pics, thread_texts
		for avatar_url in avatar_urls:
			self.handle_avatar(None, avatar_url, callback=self.handle_avatar_update)  # trigger download & update of avatar
		self.ready = True
		self.update_skin()
		if self.fav_menu and self.favlink:
			favid = parse_qs(urlparse(self.favlink).query)["p"][0] if "p=" in self.favlink else ""
			hitlist = [item for item in self.post_list if item[1] == favid]
			index = self.post_list.index(hitlist[0]) if hitlist else 0
			self.favlink = ""
		if index:
			self["menu"].setCurrentIndex(index)
		elif movetoend:
			self["menu"].goBottom()
			self["menu"].goLineUp()  # last entry is always the summary 'beteiligte Benutzer'

	def update_skin(self):
		with self.skin_lock:  # serialize concurrent calls, otherwise an outdated (shorter) list could overwrite the complete one
			if self.curr_mode == "thread":
				skin_pix = []
				for menu_pic in self.thread_pics:
					avatar_pix, _ = self.handle_avatar(None, menu_pic[0])
					statuspix = self.online if menu_pic[1] else self.offline
					skin_pix.append([None, avatar_pix, statuspix])
				skinlist = [tuple(text + pixlist) for text, pixlist in zip(self.thread_texts, skin_pix)]
			else:
				skinlist = [tuple(text + [None, None, None]) for text in self.main_texts]
			self["menu"].updateList(skinlist)
		if self.curr_mode == "thread" and self.max_pages > 1:
			self["button_page"].show()
			self["button_keypad"].show()
			self["key_page"].setText("Seite vor/zurück")
			self["key_keypad"].setText("direkt zur Seite…")
		else:
			self["button_page"].hide()
			self["button_keypad"].hide()
			self["key_page"].setText("")
			self["key_keypad"].setText("")

	def update_yellow_button(self):
		if self.fav_menu:
			self["key_yellow"].setText("")
		else:
			self["key_yellow"].setText("Favoriten aufrufen")

	def handle_avatar_update(self, widget, url, file_path):  # don't remove 'widget' here
		self.download_avatar(url, file_path)
		self.update_skin()

	def key_ok(self):
		current = self["menu"].getCurrentIndex()
		if self.curr_mode == "menu" and len(self.thread_links) > current:
			self.thread_link = self.thread_links[current]
			if self.thread_link:
				self.oldmenuindex = current
				callInThread(self.make_thread, self.display_html_error, movetoend=True)
		else:
			if current < len(self.post_list):
				post_details = self.post_list[current]
				if post_details:
					# post_list: (threadTitle, postId, postNo, avatarUrl, online, userName)
					self.session.openWithCallback(self.key_ok_cb, ATVReaderPost, post_details[0], post_details[1], self.fav_menu, self.thread_links)

	def key_ok_cb(self, home=False):
		if home:
			self["menu"].updateList([])
			callInThread(self.make_latest, self.display_html_error)

	def key_exit(self):
		if self.curr_mode == "menu":
			if exists(atvglobals.AVATAR_PATH):
				rmtree(atvglobals.AVATAR_PATH)
			self.close()
		if self.curr_mode == "thread":
			if self.fav_menu:
				self.fav_menu = False
				self.favlink = ""
				self.close()
			else:
				self.switch_to_menuview()

	def key_red(self):
		favname, favlink = self.make_favdata()
		if self.favorite_exists(self.session, favname, favlink):
			self.session.open(MessageBox, f"ABBRUCH!\n\n'{favname}'\n\nist bereits in den Favoriten vorhanden.\n", type=MessageBox.TYPE_ERROR, timeout=5, close_on_any_key=True)
		else:
			self.session.openWithCallback(boundFunction(self.key_red_cb, favname, favlink), MessageBox, f"'{favname}'\n\nzu den Favoriten hinzufügen?\n", MessageBox.TYPE_YESNO, timeout=30)

	def key_red_cb(self, favname, favlink, answer):
		if answer is True:
			self.write_favorite(self.session, favname, favlink)

	def key_green(self):
		if self.ready:
			if self.curr_mode == "menu":
				self.menuindex = self["menu"].getCurrentIndex()
				self["menu"].updateList([])
				callInThread(self.make_latest, self.display_html_error, index=self.menuindex)
			elif self.thread_link:
				self.threadindex = self["menu"].getCurrentIndex()
				self["menu"].updateList([])
				callInThread(self.make_thread, self.display_html_error, index=self.threadindex)

	def key_yellow(self):
		if self.fav_menu:
			self.session.open(MessageBox, "Dieses Fenster wurde bereits als Favorit geöffnet!\nUm auf die Favoritenliste zurückzukommen, bitte 1x 'Verlassen/Exit' drücken!\n", timeout=5, type=MessageBox.TYPE_INFO, close_on_any_key=True)
		else:
			self.fav_menu = True
			self.old_thread_link = self.thread_link
			self.session.openWithCallback(self.key_yellow_cb, ATVReaderFav, self.thread_links)

	def key_yellow_cb(self, home=False):
		self.fav_menu = False
		self.favlink = ""
		self.thread_link = self.old_thread_link
		self.update_yellow_button()
		if home:
			self["menu"].updateList([])
			callInThread(self.make_latest, self.display_html_error)

	def key_blue(self):
		if self.fav_menu:
			self.close(True)
		if self.curr_mode == "thread":
			self.switch_to_menuview()

	def switch_to_menuview(self):
		self.curr_mode = "menu"
		self["menu"].style = "default"
		self["headline"].setText("aktuelle Themen")
		self["pagecount"].setText("")
		self.update_skin()
		self["menu"].setCurrentIndex(self.oldmenuindex)

	def make_favdata(self):
		favname, favlink = "", ""
		curridx = self["menu"].getCurrentIndex()
		if self.curr_mode == "menu" and self.main_texts:
			favname = f"THEMA: {self.main_texts[curridx][0]}"
			favlink = self.thread_links[curridx]  # threadLink, e.g. https://www.opena.tv/viewtopic.php?t=66608&start=0
		elif self.curr_mode == "thread" and self.post_list:
			favname = f"BEITRAG {self.post_list[curridx][2]} von '{self.post_list[curridx][5]} 'in '{self.post_list[curridx][0]}'"
			favlink = fparser.createPostUrl(self.post_list[curridx][1])
		return favname, favlink

	def key_down(self):
		self["menu"].down()

	def key_up(self):
		self["menu"].up()

	def key_page_down(self):
		self["menu"].pageDown()

	def key_page_up(self):
		self["menu"].pageUp()

	def next_page(self):
		if self.curr_mode == "menu":
			self.key_page_down()
		elif self.curr_mode == "thread" and self.curr_page < self.max_pages:
			self.curr_page += 1
			# use url of previous entry when 'beteiligte Benutzer'
			thread_link = self.thread_link if self.thread_link else self.thread_links[self["menu"].getCurrentIndex() - 1]
			threadid = parse_qs(urlparse(thread_link).query)["t"][0] if "t=" in thread_link else ""
			if threadid:
				self.thread_link = fparser.createThreadUrl(threadid, (self.curr_page - 1) * atvglobals.POSTSPERTHREAD)
				callInThread(self.make_thread, self.display_html_error)

	def prev_page(self):
		if self.curr_mode == "menu":
			self.key_page_up()
		elif self.curr_mode == "thread" and self.curr_page > 1:
			self.curr_page -= 1
			# use url of previous entry when 'beteiligte Benutzer'
			thread_link = self.thread_link if self.thread_link else self.thread_links[self["menu"].getCurrentIndex() - 1]
			threadid = parse_qs(urlparse(thread_link).query)["t"][0] if "t=" in thread_link else ""
			if threadid:
				self.thread_link = fparser.createThreadUrl(threadid, (self.curr_page - 1) * atvglobals.POSTSPERTHREAD)
				callInThread(self.make_thread, self.display_html_error, movetoend=True)

	def goto_page(self, number):
		if self.curr_mode == "thread":
			self.session.openWithCallback(self.get_keypad, GetNumber, number)

	def get_keypad(self, number):
		if number:
			if number > self.max_pages:
				number = self.max_pages
				self.session.open(MessageBox, f"\nEs sind nur {number} Seiten verfügbar, daher wird die letzte Seite aufgerufen.", MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
			if self.curr_mode == "thread" and self.thread_link:
				threadid = parse_qs(urlparse(self.thread_link).query)["t"][0] if "t=" in self.thread_link else ""
				if threadid:
					self.thread_link = fparser.createThreadUrl(threadid, (number - 1) * atvglobals.POSTSPERTHREAD)
					callInThread(self.make_thread, self.display_html_error)

	def check_files(self):
		try:
			if not exists(atvglobals.AVATAR_PATH):
				makedirs(atvglobals.AVATAR_PATH, mode=0o700)
		except OSError as err_msg:
			self.session.open(MessageBox, f"Dateipfad für Avatare konnte nicht neu angelegt werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
		if not exists(atvglobals.FAVORITEN):
			try:
				with open(atvglobals.FAVORITEN, "w"):
					pass  # write empty file
			except OSError as err_msg:
				self.session.open(MessageBox, f"Favoriten konnten nicht neu angelegt werden:\n'{err_msg}'", type=MessageBox.TYPE_INFO, timeout=2, close_on_any_key=True)
