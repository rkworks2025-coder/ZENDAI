import sys
import os
import time
import datetime
import json
import urllib.request
import urllib.error
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import TimeoutException, StaleElementReferenceException, ElementClickInterceptedException
from webdriver_manager.chrome import ChromeDriverManager

# ==========================================
# 設定エリア
# ==========================================
DEFAULT_LOGIN_URL = "https://dailycheck.tc-extsys.jp/tcrappsweb/web/login/tawLogin.html"
ROUTINE_STATION_URL = "https://dailycheck.tc-extsys.jp/tcrappsweb/web/routineStation.html"
CANCEL_MAX_LOOP = 130
# ★全件取消の途中でTMAが502等のエラー画面を返した時の再開設定(2026-12-10)
CANCEL_RESUME_MAX = 3         # 予約履歴を開き直して続きから再開する最大回数
CANCEL_RESUME_WAIT = 10       # 再開前の待機(秒)
# 一括予約で一時的な失敗が起きた場合の最大試行回数（初回を含む）
RESERVE_MAX_ATTEMPTS = 3
# ★サーバー遅延対策(2026-10-26)
LOGIN_MAX_ATTEMPTS = 2        # ログインの試行回数
LOGIN_CONFIRM_WAIT = 30       # ログイン成功確認の待ち(秒)（旧10秒）
STATION_LIST_WAIT = 30        # 巡回ST管理画面の一覧描画待ち(秒)
SUBMIT_RESULT_WAIT = 60       # 確定ボタン押下後の結果判定待ち(秒)（旧30秒）
RESERVE_RETRY_WAIT = 3        # 一括予約の再試行前の待機(秒)。試行ごとに倍
# ★台数が多いSTの描画待ち対策(2026-12-10)
PLATE_WAIT = 90               # 車両一覧で対象ナンバーが表示されるまでの待ち上限(秒)（旧30秒）。表示され次第すぐ次へ進む

TMA_ID = os.environ.get("TMA_ID", "")
# PWは定期的にmode1/mode2で切り替わるため、実行時にpw_modeで指定する
PW_TABLE = {
    "mode1": os.environ.get("TMA_PW_MODE1", ""),
    "mode2": os.environ.get("TMA_PW_MODE2", ""),
}
# ★担当者A（戸島）用のログイン情報。payloadのtantoushaが"A"のときだけ使う
#   （"B"または未指定は従来通り上の片山用を使う。手動実行workflow_dispatchの互換のため）
TMA_ID_TJM = os.environ.get("TMA_ID_TJM", "")
PW_TABLE_TJM = {
    "mode1": os.environ.get("TMA_PW_MODE1_TJM", ""),
    "mode2": os.environ.get("TMA_PW_MODE2_TJM", ""),
}
EVIDENCE_DIR = "evidence"

# ==========================================
# 共通関数群
# ==========================================
def get_chrome_driver():
    # TMA-Auto-Input / yoyakuLong と同じ、実績のあるオプション構成に統一
    options = Options()
    options.add_argument('--headless') # GitHub Actions上では必須
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--window-size=1920,1080')
    options.add_argument('--disable-gpu')
    options.add_argument('--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36')

    service = Service(ChromeDriverManager().install())
    return webdriver.Chrome(service=service, options=options)

def take_screenshot(driver, name):
    if not os.path.exists(EVIDENCE_DIR):
        os.makedirs(EVIDENCE_DIR)
    timestamp = datetime.datetime.now().strftime('%H%M%S')
    filename = f"{EVIDENCE_DIR}/{name}_{timestamp}.png"
    try:
        driver.save_screenshot(filename)
        print(f"   [写] 保存: {filename}")
    except:
        print("   [写] 撮影失敗")

def click_strict(driver, selector_str, timeout=30):
    """汎用クリック関数 (Timeout: 30s)"""
    by_method = By.XPATH if selector_str.startswith("/") or selector_str.startswith("(") else By.CSS_SELECTOR
    try:
        el = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((by_method, selector_str)))
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.5)
        el.click()
        print(f"   [OK] Click: {selector_str}")
    except Exception as e:
        take_screenshot(driver, "ERROR_ClickFailed")
        raise Exception(f"クリック不可 (Timeout): {selector_str}") from e

def input_strict(driver, selector_str, value):
    """入力関数 (Timeout: 30s)"""
    by_method = By.XPATH if selector_str.startswith("/") else By.CSS_SELECTOR
    try:
        el = WebDriverWait(driver, 30).until(EC.visibility_of_element_located((by_method, selector_str)))
        el.clear()
        el.send_keys(str(value))
        print(f"   [OK] Input: {value} -> {selector_str}")
    except Exception as e:
        take_screenshot(driver, "ERROR_InputFailed")
        raise Exception(f"入力失敗 (Timeout): {selector_str}") from e

def save_page_source(driver, name):
    """診断用: 現在のページHTMLをevidenceに保存"""
    if not os.path.exists(EVIDENCE_DIR):
        os.makedirs(EVIDENCE_DIR)
    timestamp = datetime.datetime.now().strftime('%H%M%S')
    filename = f"{EVIDENCE_DIR}/{name}_{timestamp}.html"
    try:
        with open(filename, "w", encoding="utf-8") as f:
            f.write(driver.page_source)
        print(f"   [HTML] 保存: {filename}")
    except Exception as e:
        print(f"   [HTML] 保存失敗: {e}")

def xpath_literal(s):
    """XPath用の文字列リテラル化（ステーション名に ' や " が含まれても壊れないようにする）"""
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    parts = s.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"

class ReservationRejected(Exception):
    """TMAに予約を拒否された（送信後もフォームに留まった＝他の予約と重複など）。リトライしない。"""
    pass

class ReservationUnknown(Exception):
    """送信後に結果を判定できなかった（予約が入った可能性あり）。二重予約防止のためリトライしない。"""
    pass

# ==========================================================
# ★「さらに読み込む」対応（2026-12-23 TMA改修）
# TMAの車両一覧は最初の10台しか予約表が表示されず、11台目以降は画面下部の
# 「さらに読み込む」を押すごとに10台ずつ追加表示される。
# is_ready(d) が結果を返すまで待ち、ボタンが出ていれば押して続きを表示させる。
# ボタンが出ないステーション（10台以下）では、従来どおり待つだけ。
# ※車両の枠（car-list-box）は最初から全台分あり、予約表だけが後から入る。
#   全台表示した後もボタンは消えないため、終わりの判定にボタンの有無は使わない。
# ==========================================================
LOAD_MORE_STEP = 10   # 1回の押下で追加表示される台数（TMAの仕様）
LOAD_MORE_STALL = 15  # 表示台数がこの秒数増えなければ、ボタンを押す（押し直す）

def find_load_more_button(d):
    """押せる状態の「さらに読み込む」を返す（無い・読み込み中はNone）"""
    return d.execute_script("""
        function shown(e){ return e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden'; }
        if (Array.from(document.querySelectorAll('.loading-view')).some(shown)) return null;
        var hit = Array.from(document.querySelectorAll('a,button,input,span,div,p')).filter(function(e){
            var t = (e.tagName === 'INPUT' ? e.value : e.textContent) || '';
            return t.replace(/\\s/g, '') === 'さらに読み込む' && shown(e) && !e.disabled;
        });
        return hit.length ? hit[hit.length - 1] : null;
    """)

def count_loaded_vehicles(d):
    """予約表のデータまで表示された車両の台数"""
    return d.execute_script("""
        return Array.from(document.querySelectorAll('.car-list-box')).filter(function(b){
            return b.querySelector('td.vacant,td.full,td.impossible,td.others,td.myself');
        }).length;
    """)

def wait_with_load_more(d, is_ready, timeout):
    """is_ready(d)が結果を返すまで「さらに読み込む」を押しながら待つ。
    timeoutは追加表示が進むたびに数え直す。時間切れはTimeoutExceptionを送出"""
    clicks = 0
    loaded = count_loaded_vehicles(d)
    changed_at = time.monotonic()
    deadline = changed_at + timeout
    while True:
        result = is_ready(d)
        if result:
            return result
        now = time.monotonic()
        current = count_loaded_vehicles(d)
        if current != loaded:
            loaded = current
            changed_at = now
            if clicks:
                deadline = now + timeout
        if now > deadline:
            raise TimeoutException(f"{timeout}秒以内に表示が揃いませんでした")
        if loaded >= LOAD_MORE_STEP * (clicks + 1) or now - changed_at >= LOAD_MORE_STALL:
            button = find_load_more_button(d)
            if button is not None:
                clicks += 1
                print(f"   [さらに読み込む] {clicks}回目を押下（表示済み{loaded}台）")
                try:
                    d.execute_script("arguments[0].click();", button)
                except StaleElementReferenceException:
                    pass  # 押す直前に画面が描き直された場合。次の周回で探し直す
                changed_at = time.monotonic()
        time.sleep(0.5)

def safe_click(driver, el):
    """通常クリック。別要素に遮られた場合のみJavaScriptで直接クリックし直す。"""
    try:
        el.click()
    except ElementClickInterceptedException:
        print("   [注意] クリックが遮られたため、JavaScriptで直接クリックします。")
        driver.execute_script("arguments[0].click();", el)

def get_form_error_text(driver):
    """予約フォーム上に表示されたエラー文を取得する（取れなければ空文字）"""
    xpath = ("//*[contains(@class, 'error') or contains(@class, 'alert') or contains(@class, 'invalid') "
             "or contains(@class, 'message')][normalize-space()]")
    try:
        for el in driver.find_elements(By.XPATH, xpath):
            if el.is_displayed():
                txt = " ".join(el.text.split())
                if txt:
                    return txt[:100]
    except Exception:
        pass
    return ""

def is_reservation_completed(driver):
    """TMAの予約完了メッセージ（「予約が完了しました」）が画面に表示されているか"""
    try:
        for el in driver.find_elements(By.XPATH, "//*[contains(normalize-space(.), '予約が完了しました') and not(*[contains(normalize-space(.), '予約が完了しました')])]"):
            if el.is_displayed():
                return True
    except StaleElementReferenceException:
        pass
    return False

def get_confirm_popup_text(driver):
    """確認ポップアップに書かれている文を取得する（取れなければ「取得できず」）"""
    try:
        txt = driver.find_element(By.ID, "confirmPopupMessageContents").get_attribute("textContent")
        return " ".join((txt or "").split())[:200] or "取得できず"
    except Exception:
        return "取得できず"

def visible_form_buttons(driver, xpath):
    """画面に表示されている予約フォームの「登録」ボタンだけを返す（非表示で残っているものは除外）"""
    result = []
    try:
        for el in driver.find_elements(By.XPATH, xpath):
            if el.is_displayed():
                result.append(el)
    except StaleElementReferenceException:
        pass
    return result

def handle_popups(driver):
    """ボタン押下後のポップアップ処理セット（確認ダイアログ等）"""
    try:
        confirm_btn = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable((By.ID, "posupMessageConfirmOk"))
        )
        print("   確認ポップアップ検知 -> 「OK/完了」をクリック")
        driver.execute_script("arguments[0].click();", confirm_btn)
        time.sleep(1)
    except:
        pass 

def login_(driver, password):
    """ログイン処理
    ★サーバー遅延対策(2026-10-26): 成功確認の待ちを10秒→30秒に延長し、
    失敗時は10秒あけて1回だけやり直す（重い時間帯の一時的な失敗で全体が止まらないように）"""
    print("\n--- [1] ログイン ---")
    last_err = None
    for attempt in range(1, LOGIN_MAX_ATTEMPTS + 1):
        try:
            driver.get(DEFAULT_LOGIN_URL)
            id_parts = TMA_ID.split("-")
            input_strict(driver, "#cardNo1", id_parts[0])
            input_strict(driver, "#cardNo2", id_parts[1])
            input_strict(driver, "#password", password)
            click_strict(driver, ".btn-primary")

            # ログイン成功判定: <main>タグの有無だけでは認証エラー画面でも素通りしてしまうため、
            # ログイン後の共通ヘッダーにしか存在しない「ログアウト」ボタンの存在で判定する
            WebDriverWait(driver, LOGIN_CONFIRM_WAIT).until(
                EC.presence_of_element_located((By.XPATH, "//input[@type='submit' and @value='ログアウト']"))
            )
            print("   ログインに成功しました。")
            return
        except Exception as e:
            last_err = e
            print(f"   [注意] ログイン失敗 {attempt}/{LOGIN_MAX_ATTEMPTS}: {str(e).splitlines()[0][:100] if str(e) else type(e).__name__}")
            if attempt < LOGIN_MAX_ATTEMPTS:
                time.sleep(10)
    take_screenshot(driver, "ERROR_LoginFailed")
    raise Exception("ログインに失敗しました（PASS/pw_modeが正しくない可能性があります）") from last_err

def is_on_login_page(driver):
    """★ログイン画面へ戻されている（セッション切れ）かどうか"""
    try:
        return "login" in driver.current_url.lower()
    except Exception:
        return False

# ==========================================
# 予約処理 (修正版：3ステップ遷移対応)
# ==========================================
def reserve_vehicle(driver, station, plate, reservation_time):
    print(f"\n--- [処理開始] 新規予約: ST {station} / 車両 {plate} / 日時 {reservation_time} ---")
    
    date_part, time_part = reservation_time.split(" ")
    hour_part, minute_part = time_part.split(":")
    
    wait = WebDriverWait(driver, 15)
    
    # ----------------------------------------------------
    # STEP 1: 巡回ST管理画面で対象ステーションをクリック
    # ----------------------------------------------------
    driver.get(ROUTINE_STATION_URL)
    print("   [STEP 1] 巡回ST管理画面でステーションを検索中...")

    # ★サーバー遅延対策: 一覧（ステーション名）か「次へ」ボタンが描画されるまで待ってから探す
    #   （描画前に探すと「ステーションが見つかりません」と誤判定し、試行回数を一瞬で使い切っていた）
    try:
        WebDriverWait(driver, STATION_LIST_WAIT).until(
            lambda d: d.find_elements(By.XPATH, "//span[contains(@class, 'assignStationNm')] | //a[@id='assignNextPageBtn']")
        )
    except TimeoutException:
        if is_on_login_page(driver):
            raise Exception("ログイン画面へ戻されました（セッション切れ）")
        take_screenshot(driver, "ERROR_StationListNotLoaded")
        raise Exception(f"巡回ST管理画面の一覧が{STATION_LIST_WAIT}秒以内に表示されませんでした")

    station_found = False
    while True:
        # aタグの中に指定のステーション名を持つspanがあるか探す
        station_links = driver.find_elements(By.XPATH, f"//a[.//span[contains(@class, 'assignStationNm') and contains(text(), {xpath_literal(station)})]]")
        
        if station_links:
            print(f"   対象ステーション '{station}' を発見しました。車両一覧へ遷移します。")
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", station_links[0])
            time.sleep(0.5)
            safe_click(driver, station_links[0])
            station_found = True
            break
        else:
            # 次のページへ (id="assignNextPageBtn" をクリック)
            next_buttons = driver.find_elements(By.XPATH, "//a[@id='assignNextPageBtn']")
            if next_buttons and next_buttons[0].is_displayed():
                print("   現在のページに対象STがないため、次のページへ遷移します。")
                # ページ遷移待ち: 固定2秒ではなく「一覧の先頭STが切り替わるまで」待つ（上限20秒）
                old_names = driver.find_elements(By.XPATH, "//span[contains(@class, 'assignStationNm')]")
                old_el = old_names[0] if old_names else None
                old_text = old_el.text if old_el else ""
                driver.execute_script("arguments[0].click();", next_buttons[0])

                def _list_changed(d):
                    try:
                        cur = d.find_elements(By.XPATH, "//span[contains(@class, 'assignStationNm')]")
                        if not cur:
                            return False
                        return cur[0] != old_el or cur[0].text != old_text
                    except StaleElementReferenceException:
                        return False

                try:
                    WebDriverWait(driver, 20).until(_list_changed)
                except TimeoutException:
                    # 切替を検知できなくてもエラーにはせず、そのまま次の検索に進む
                    print("   [注意] ページ切替を20秒以内に検知できませんでした。検索を続行します。")
                time.sleep(0.3)
            else:
                take_screenshot(driver, "ERROR_StationNotFound")
                raise Exception(f"エラー: 対象ステーション '{station}' が見つかりませんでした。")
                
    if not station_found:
        return

    # ----------------------------------------------------
    # STEP 2: 車両一覧画面で黄色い「予約」ボタンをクリック
    # ----------------------------------------------------
    print(f"   [STEP 2] 車両一覧画面で対象車両 '{plate}' の予約ボタンを検索中...")
    # 画面遷移の固定待機（2秒）は廃止し、下の車両ナンバー出現待ち（上限30秒）で遷移完了を判定する

    # 対象の車両ナンバーが画面内に表示されるまで待機
    print("   [STEP 2-b] 対象車両ナンバーの出現を待機中...")
    # 画面表示は「多摩 503 ワ 1661」のようにスペース区切りのため、
    # DOM側のテキストからスペース（半角・全角）を除去してから比較する
    plate_xpath = f"//*[contains(translate(text(), ' 　', ''), {xpath_literal(plate)})]"
    # ★台数が多いSTは描画に30秒以上かかり、毎回同じ30秒で打ち切られてリトライでも失敗していたため上限を延長。
    #   見つからなかった時は原因を確定できるよう、画面のスクショとHTMLを残す
    try:
        # ★11台以上のSTは「さらに読み込む」を押し、対象車両の予約ボタンが画面に出るまで待つ
        def plate_ready(d):
            if not d.find_elements(By.XPATH, plate_xpath):
                return False
            if len(d.find_elements(By.CLASS_NAME, "car-list-box")) <= LOAD_MORE_STEP:
                return True
            btns = d.find_elements(By.XPATH, f"({plate_xpath}/ancestor::div[contains(@class, 'car-list-box')])[1]//span[contains(@class, 'link-btn')]/a[contains(., '予約')] | ({plate_xpath}/ancestor::div[contains(@class, 'car-list-box')])[1]//button[contains(., '予約')]")
            try:
                return bool(btns) and btns[0].is_displayed()
            except StaleElementReferenceException:
                return False
        wait_with_load_more(driver, plate_ready, PLATE_WAIT)
    except TimeoutException:
        if is_on_login_page(driver):
            raise Exception("ログイン画面へ戻されました（セッション切れ）")
        take_screenshot(driver, "ERROR_PlateNotFound")
        save_page_source(driver, "ERROR_PlateNotFound")
        raise Exception(f"車両一覧に対象ナンバー '{plate}' が{PLATE_WAIT}秒以内に表示されませんでした")
    print("   [STEP 2-c] 対象車両ナンバーを検出しました。")

    # 対象車両を囲む「car-list-box」（1台分の情報だけを含む最小単位）を直接特定する。
    # 以前は ancestor::*[position()<=3] で祖先3階層をまとめて取得していたが、
    # Seleniumが返す順序は外側の要素が先になるため、3階層目（最も外側）が
    # 「STの全車両を含むリスト全体」に達してしまい、その中の最初の予約リンク
    # （＝ドキュメント順で先に出現する別車両のリンク）を誤ってクリックする不具合があった。
    # car-list-box要素はちょうど1台分のみを囲むため、これをピンポイントに取得する。
    print("   [STEP 2-d] 対象車両を囲む car-list-box を特定中...")
    reserve_button = None
    try:
        car_block = driver.find_element(By.XPATH, f"({plate_xpath}/ancestor::div[contains(@class, 'car-list-box')])[1]")
        btns = car_block.find_elements(By.XPATH, ".//span[contains(@class, 'link-btn')]/a[contains(., '予約')] | .//button[contains(., '予約')]")
        if btns:
            reserve_button = btns[0]
            print("   [STEP 2-e] 対象車両の予約ボタンを発見しました。")
    except Exception as e:
        print(f"   [STEP 2-f] car-list-box特定中にエラー: {e}")

    if reserve_button:
        print(f"   対象車両 '{plate}' の予約ボタンを発見しました。予約入力画面へ遷移します。")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", reserve_button)
        time.sleep(0.5)
        safe_click(driver, reserve_button)
    else:
        take_screenshot(driver, "ERROR_VehicleNotFound")
        raise Exception(f"エラー: 車両 '{plate}' またはその予約ボタンが見つかりませんでした。")

    # ----------------------------------------------------
    # STEP 3: 予約入力画面 (プルダウン操作)
    # ----------------------------------------------------
    print("   [STEP 3] 予約入力画面の読み込みを待機しています...")
    # 確定ボタンのクリックが通ったかどうか（通った後の失敗はリトライすると二重予約の恐れがある）
    submitted = False
    try:
        # 日付選択のプルダウンが表示されるまで待機
        use_date_element = wait.until(EC.presence_of_element_located((By.XPATH, "//select[contains(@name, 'Date') or contains(@id, 'Date') or contains(@name, 'date')]")))
        
        # 1. 日付
        print(f"   [STEP 3-a] 日付プルダウンを選択します: {date_part}")
        select_date = Select(use_date_element)
        select_date.select_by_value(date_part)

        # TMA側は日付選択直後、まだ元の時刻（現在時刻付近）のタイムラインを表示しており、
        # 時刻プルダウンの選択肢がJSで非同期に再生成される可能性があるため、
        # 少し待機してから時刻を操作する
        time.sleep(1.5)

        # 2. 時間(時)
        print(f"   [STEP 3-c] 時プルダウンを選択します: {hour_part}")
        select_hour = Select(driver.find_element(By.XPATH, "//select[contains(@name, 'Hour') or contains(@id, 'Hour') or contains(@name, 'hour')]"))
        select_hour.select_by_value(hour_part)

        time.sleep(1.0)

        # 3. 時間(分)
        print(f"   [STEP 3-e] 分プルダウンを選択します: {minute_part}")
        select_minute = Select(driver.find_element(By.XPATH, "//select[contains(@name, 'Minute') or contains(@id, 'Minute') or contains(@name, 'minute')]"))
        select_minute.select_by_value(minute_part)
        
        # 4. 【超重要】予約時間を15分に変更
        print("   【重要】予約時間をデフォルトの30分から15分に変更します。")
        select_duration = Select(driver.find_element(By.XPATH, "//select[contains(@name, 'Time') or contains(@id, 'Time') or contains(@name, 'duration') or contains(@name, 'useTime') or contains(@name, 'Priod') or contains(@id, 'Priod')]"))
        try:
            select_duration.select_by_value("15")
        except:
            select_duration.select_by_visible_text("15分")
        
        # 5. 確定ボタンのクリック
        print("   予約内容を確定します。")
        submit_button = driver.find_element(By.XPATH, "//button[contains(text(), '確認') or contains(text(), '確定') or contains(text(), '登録')] | //input[@type='submit' and (contains(@value, '確認') or contains(@value, '確定') or contains(@value, '登録'))]")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", submit_button)
        time.sleep(0.5)
        submit_button.click()
        submitted = True

        # 確定後の待機: 固定3秒＋ポップアップ待ち5秒をやめ、
        # 「確認ポップアップが出る」か「予約フォームから画面が切り替わる」のどちらかを待つ
        # （★サーバー遅延対策: 上限30秒→SUBMIT_RESULT_WAIT=60秒）
        form_btn_xpath = "//input[@type='submit' and contains(@value, '登録')] | //button[contains(text(), '登録')]"

        def _after_submit(d):
            try:
                # 予約完了メッセージが出たら即完了（裏に非表示の登録ボタンが残っていても成功）
                if is_reservation_completed(d):
                    return "done"
                pop = d.find_elements(By.ID, "posupMessageConfirmOk")
                if pop and pop[0].is_displayed():
                    return "popup"
                submit_button.is_enabled()  # 画面が切り替わっていれば stale 例外になる
                if not visible_form_buttons(d, form_btn_xpath):
                    return "left"
                return False
            except StaleElementReferenceException:
                return "left"

        try:
            state = WebDriverWait(driver, SUBMIT_RESULT_WAIT).until(_after_submit)
        except TimeoutException:
            state = None

        if state is None:
            take_screenshot(driver, "ERROR_NoResponseAfterSubmit")
            raise ReservationUnknown(f"送信後{SUBMIT_RESULT_WAIT}秒以内に画面が変化せず、予約の成否を判定できませんでした")

        # ポップアップを先に閉じると予約履歴画面へ移り、「予約が完了しました」を読めなくなる
        # （予約は入っているのに「要確認」になる）。閉じる前に完了メッセージが出るのを待つ
        if state == "popup":
            try:
                WebDriverWait(driver, 10).until(is_reservation_completed)
            except TimeoutException:
                pass

        if state == "popup" and not is_reservation_completed(driver):
            print(f"   [記録] 完了メッセージの無いポップアップの文: {get_confirm_popup_text(driver)}")
            print("   確認ポップアップ検知 -> 「OK/完了」をクリック")
            pop_btn = driver.find_element(By.ID, "posupMessageConfirmOk")
            driver.execute_script("arguments[0].click();", pop_btn)

            def _left_form(d):
                try:
                    if is_reservation_completed(d):
                        return True
                    submit_button.is_enabled()
                    return not visible_form_buttons(d, form_btn_xpath)
                except StaleElementReferenceException:
                    return True

            try:
                WebDriverWait(driver, 20).until(_left_form)
            except TimeoutException:
                pass

        # 成功判定（★偽の成功を防ぐため、positiveな「予約完了」確認を必須にする）:
        #   1) 「予約が完了しました」の完了メッセージが出ていれば成功。
        #   2) 送信前と同じ「登録」ボタンが残っていれば、TMAに拒否された（例: 予約できない時間帯）。
        #   3) 完了メッセージも出ず・登録ボタンも無い場合は、画面は切り替わったが予約完了を
        #      確認できていない。以前はこれを無条件に成功としていたため、実際には予約されて
        #      いないのに「予約済」と表示される偽の成功が起きた（例: 多摩503ワ2794）。
        #      ここは成功にせず「要確認(ReservationUnknown)」とし、二重予約防止のため再試行しない。
        # 画面は切り替わったが完了メッセージがまだ見えない場合に備え、少しだけ完了を待つ（取りこぼし防止）
        if not is_reservation_completed(driver) and not visible_form_buttons(driver, form_btn_xpath):
            try:
                WebDriverWait(driver, 10).until(lambda d: is_reservation_completed(d))
            except TimeoutException:
                pass

        if is_reservation_completed(driver):
            print("   [OK] 予約処理が完了しました。")
        else:
            still_on_form = visible_form_buttons(driver, form_btn_xpath)
            if still_on_form:
                # 登録ボタンが残っている = TMAに拒否された（枠埋まり・予約不可時間帯など）
                save_page_source(driver, "ERROR_StillOnReservationForm")
                take_screenshot(driver, "ERROR_ReservationRejected")
                err_text = get_form_error_text(driver)
                raise ReservationRejected(err_text or "TMAのエラー文を取得できませんでした（evidence参照）")
            # 完了メッセージ無し・登録ボタン無し = 成否を確定できない。
            # ここを成功にすると「未予約なのに予約済」の偽の成功になるため、要確認とする。
            save_page_source(driver, "ERROR_NoCompletionConfirm")
            take_screenshot(driver, "ERROR_NoCompletionConfirm")
            raise ReservationUnknown("送信後、予約完了メッセージを確認できませんでした（偽の成功を防ぐため要確認。TMAに実際に入っているか確認してください）")

    except (ReservationRejected, ReservationUnknown):
        raise
    except Exception as e:
        print(f"   [エラー] 予約入力中の処理に失敗しました: {e}")
        take_screenshot(driver, "ERROR_ReservationInput")
        if submitted:
            # 確定ボタンを押した後の想定外エラーは、予約が入った可能性があるためリトライ対象にしない
            raise ReservationUnknown(f"送信後にエラー: {str(e).splitlines()[0][:100] if str(e) else type(e).__name__}") from e
        raise e

# ==========================================
# 全件予約取消処理
# ==========================================
def open_reserve_history(driver):
    """「予約履歴」リンクをクリックして予約一覧を開く（直接URLアクセスはしない）。
    このリンクは<main>の外（ヘッダーのハンバーガーメニュー内）にあり、メニュー未展開時は
    画面上非表示のため、通常クリックではなくJS経由でクリックする。"""
    reserve_link = WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.XPATH, "//a[contains(@class,'nav-link') and contains(@href,'reserveHistory')]"))
    )
    driver.execute_script("arguments[0].click();", reserve_link)
    WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.ID, "reserveList")))

def cancel_all_reservations(driver, password=None):
    print("\n--- [処理開始] 全件予約取消 ---")
    count = 0
    resumes = 0  # ★エラー画面から再開した回数

    # 最初の1回だけ、実際の「予約履歴」リンクをクリックして遷移する（直接URLアクセスはしない）。
    # このリンクは<main>の外（ヘッダーのハンバーガーメニュー内）にあり、メニュー未展開時は
    # 画面上非表示のため、通常クリックではなくJS経由でクリックする。
    open_reserve_history(driver)

    for i in range(CANCEL_MAX_LOOP):
        boxes = driver.find_elements(By.XPATH, "//div[@id='reserveList']//div[contains(@class, 'car-list-box')]")

        if not boxes:
            print(f"   取消対象なし。処理を終了します。（合計 {count} 件取消）")
            break

        try:
            # リロード検知用に、今のreserveList要素を控えておく
            old_list_el = driver.find_element(By.ID, "reserveList")

            cancel_btn = WebDriverWait(driver, 15).until(
                EC.element_to_be_clickable((By.XPATH, "(//div[@id='reserveList']//div[contains(@class, 'car-list-box')])[1]//button[contains(@class, 'submit-btn') and contains(text(), '取消')]"))
            )
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", cancel_btn)
            time.sleep(0.3)
            cancel_btn.click()
            handle_popups(driver)

            # 取消確定後はフォーム送信によりページが自動リロードされる。
            # 直接URLへ再アクセスはせず、古い要素が失われて新しい一覧が描画されるのを待つ。
            WebDriverWait(driver, 20).until(EC.staleness_of(old_list_el))
            WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.ID, "reserveList")))

            count += 1
            print(f"   [OK] {count}件目を取消しました。")
        except Exception as e:
            take_screenshot(driver, "ERROR_CancelFailed")
            # ★TMAが一時的にエラー画面（502 Bad Gateway等）を返した場合は、少し待って
            #   予約履歴を開き直し、残っている予約の続きから再開する（最大 CANCEL_RESUME_MAX 回）。
            #   予約履歴に残っているものを上から取り消すため、二重取消にはならない。
            if resumes >= CANCEL_RESUME_MAX:
                raise Exception(f"取消処理中にエラーが発生しました（{count}件処理済み・再開{resumes}回）") from e
            resumes += 1
            reason = str(e).split("\n")[0][:100] or type(e).__name__
            print(f"   [再開 {resumes}/{CANCEL_RESUME_MAX}] 取消中にエラー（{reason}）。{CANCEL_RESUME_WAIT}秒待って予約履歴を開き直します。（{count}件処理済み）")
            time.sleep(CANCEL_RESUME_WAIT)
            try:
                driver.get(ROUTINE_STATION_URL)
                if is_on_login_page(driver):
                    if not password:
                        raise Exception("ログイン画面へ戻されました（セッション切れ）")
                    print("   ログイン画面へ戻されていたため再ログインします。")
                    login_(driver, password)
                open_reserve_history(driver)
            except Exception as e2:
                take_screenshot(driver, "ERROR_CancelResumeFailed")
                raise Exception(f"取消処理の再開に失敗しました（{count}件処理済み）") from e2
    else:
        print(f"   [警告] ループ上限（{CANCEL_MAX_LOOP}回）に到達したため処理を終了します。（合計 {count} 件取消）")

    take_screenshot(driver, "SUCCESS_AllCancelled")
    print(f"   [OK] 全件取消処理が完了しました。（合計 {count} 件）")

# ==========================================
# リスト一括予約処理
# ==========================================
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """リダイレクトを追わない（GAS Web AppはPOST処理後に結果ページへ302転送するが、
    転送先の取得で一時的に404が返ることがあるため、転送先は取りに行かない）"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

_callback_opener = urllib.request.build_opener(_NoRedirect)
CALLBACK_MAX_ATTEMPTS = 3

def post_callback(callback_url, token, row, status, message):
    """1件ごとの結果をGAS（全台予約管理メイン）へ送り、「自動予約用」シートG列に書き込ませる。
    GASが処理を受け付けた時点（2xx または 転送応答の3xx）で成功とする。
    通信エラー・5xx等は数秒あけて最大 CALLBACK_MAX_ATTEMPTS 回まで送り直す。
    送信に失敗しても予約処理自体は止めない。成功/失敗を bool で返す。"""
    if not callback_url:
        return True
    body = json.dumps({
        "action": "reportReserveResult",
        "token": token,
        "row": row,
        "status": status,
        "message": message,
    }).encode("utf-8")

    last_err = ""
    for attempt in range(1, CALLBACK_MAX_ATTEMPTS + 1):
        req = urllib.request.Request(
            callback_url, data=body, method="POST",
            headers={"Content-Type": "text/plain;charset=utf-8"}
        )
        try:
            with _callback_opener.open(req, timeout=30) as res:
                res.read()
            return True
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                # GASが処理を終えて結果ページへ転送しようとしている＝受け付け済み
                return True
            last_err = f"HTTP {e.code}"
        except Exception as e:
            last_err = str(e)
        if attempt < CALLBACK_MAX_ATTEMPTS:
            time.sleep(3)

    print(f"   [通知] GASへの結果送信に失敗しました（行{row}、{CALLBACK_MAX_ATTEMPTS}回試行）: {last_err}")
    return False

def is_driver_alive(driver):
    try:
        _ = driver.title
        return True
    except Exception:
        return False

def reserve_list(driver, password, items, callback_url, token):
    """items: [{"r": 行番号, "st": ステーション, "pl": ナンバー, "t": "YYYY-MM-DD HH:MM"}, ...]
    1件失敗しても止めず、次の行へ進む。ブラウザが落ちた場合は再起動して再ログインする。
    一時的な失敗は最大 RESERVE_MAX_ATTEMPTS 回まで試行する。
    TMAに拒否された場合（枠埋まり）と、送信後に判定できない場合（要確認）はリトライしない。"""
    total = len(items)
    print(f"\n--- [処理開始] リスト一括予約: {total}件 ---")
    ok_count = 0
    ng_list = []
    unsynced_rows = []  # G列への書き込み（GAS通知）に失敗した行

    for i, item in enumerate(items, start=1):
        row = item.get("r")
        station = str(item.get("st", "")).strip()
        plate = str(item.get("pl", "")).strip()
        rtime = str(item.get("t", "")).strip()
        # GitHub Actionsのログで1件ごとに折りたたみ表示にする（::group:: / ::endgroup::）
        print(f"::group::[{i}/{total}] 行{row} {rtime} {station} {plate}")
        started = time.time()
        result_ok = False
        err_msg = ""

        for attempt in range(1, RESERVE_MAX_ATTEMPTS + 1):
            if attempt > 1:
                print(f"   ---- リトライ {attempt}/{RESERVE_MAX_ATTEMPTS} ----")
            try:
                if not is_driver_alive(driver):
                    print("   ブラウザが停止していたため再起動して再ログインします。")
                    try:
                        driver.quit()
                    except Exception:
                        pass
                    driver = get_chrome_driver()
                    login_(driver, password)

                reserve_vehicle(driver, station, plate, rtime)
                result_ok = True
                break
            except ReservationRejected as e:
                err_msg = f"枠埋まり: {e}"
                print(f"   [NG] 行{row} はTMAに拒否されました（リトライしません）: {e}")
                break
            except ReservationUnknown as e:
                err_msg = f"要確認: {e}"
                print(f"   [要確認] 行{row} は予約の成否を判定できませんでした（二重予約防止のためリトライしません）: {e}")
                break
            except Exception as e:
                last = str(e).split("\n")[0][:120] or type(e).__name__
                print(f"   [NG] 行{row} 試行{attempt}回目で失敗: {last}")
                if attempt >= RESERVE_MAX_ATTEMPTS:
                    err_msg = f"{RESERVE_MAX_ATTEMPTS}回試行して失敗: {last}"
                else:
                    # ★サーバー遅延対策: 再試行の前に少し待つ（重い時間帯に即再試行して同じ失敗を繰り返さないように）
                    time.sleep(RESERVE_RETRY_WAIT * (2 ** (attempt - 1)))
                    # ★セッション切れ（ログイン画面へ戻された）なら再ログインしてから再試行する
                    if is_driver_alive(driver) and is_on_login_page(driver):
                        print("   ログイン画面へ戻されていたため再ログインします。")
                        try:
                            login_(driver, password)
                        except Exception as le:
                            print(f"   [NG] 再ログインに失敗しました: {str(le).splitlines()[0][:100]}")
        print("::endgroup::")

        # 折りたたみの外に、1件ごとの結果・所要時間・累計を表示する
        elapsed = int(time.time() - started)
        if result_ok:
            ok_count += 1
            synced = post_callback(callback_url, token, row, "ok", "")
        else:
            ng_list.append((row, plate, err_msg))
            synced = post_callback(callback_url, token, row, "ng", err_msg)
        if not synced:
            unsynced_rows.append(row)
        status_label = "OK" if result_ok else f"NG（{err_msg}）"
        print(f"[{i}/{total}] {status_label} {elapsed}秒 / 累計 成功{ok_count}・失敗{len(ng_list)} / 残り{total - i}件")

    print(f"\n--- リスト一括予約 完了: 成功 {ok_count}件 / 失敗 {len(ng_list)}件（全{total}件） ---")
    for row, plate, msg in ng_list:
        print(f"   NG 行{row} {plate}: {msg}")
    if unsynced_rows:
        print(f"   G列未反映: 行{', 行'.join(str(r) for r in unsynced_rows)}（TMAへの予約結果は上のログが正）")
    return driver, ok_count, ng_list

# ==========================================
# メイン処理
# ==========================================
def main():
    print("=== TMA Auto Reservation System Start ===")

    if len(sys.argv) < 2:
        print("Error: No payload provided.")
        sys.exit(1)
    
    try:
        # JSON形式の引数を受け取る
        payload_str = sys.argv[1]
        data = json.loads(payload_str)
        target_action = data.get('action', 'reserve')
        print(f"Action -> {target_action}")
    except Exception as e:
        print(f"Error parsing payload: {e}")
        sys.exit(1)

    # ★担当者の切り替え（A=戸島 / B=片山。未指定はB）
    global TMA_ID
    tantousha = str(data.get('tantousha') or 'B').strip().upper()
    if tantousha not in ('A', 'B'):
        print(f"Error: tantoushaは 'A' か 'B' のいずれかを指定してください（受信値: {tantousha}）")
        sys.exit(1)
    pw_table = PW_TABLE
    if tantousha == 'A':
        TMA_ID = TMA_ID_TJM
        pw_table = PW_TABLE_TJM
    print(f"担当者 -> {'戸島(A)' if tantousha == 'A' else '片山(B)'}")
    if not TMA_ID or "-" not in TMA_ID:
        print(f"Error: 担当者{tantousha}のTMA_IDがSecretsに設定されていないか、「0030-担当者ID」形式になっていません")
        sys.exit(1)

    pw_mode = data.get('pw_mode')
    if pw_mode not in pw_table:
        print(f"Error: pw_modeは 'mode1' か 'mode2' のいずれかを指定してください（受信値: {pw_mode}）")
        sys.exit(1)
    password = pw_table[pw_mode]
    if not password:
        print(f"Error: 担当者{tantousha}の{pw_mode}のPWがSecretsに設定されていません")
        sys.exit(1)

    driver = get_chrome_driver()
    exit_code = 0

    try:
        # [1] ログイン
        login_(driver, password)

        # [2] アクションに応じた処理の実行
        if target_action == 'reserve':
            target_station = data.get('station', '大和テストステーション')
            target_plate = data.get('plate', '品川500あ1234')
            reservation_time = data.get('reservation_time', '2026-02-24 10:30')
            print(f"Target -> ST: {target_station}, Plate: {target_plate}, Time: {reservation_time}")
            reserve_vehicle(driver, target_station, target_plate, reservation_time)
        elif target_action == 'reserve_list':
            items = data.get('items') or []
            if not items:
                raise Exception("予約リスト（items）が空です")
            driver, ok_count, ng_list = reserve_list(
                driver, password, items,
                data.get('callback_url', ''), data.get('token', '')
            )
            # 1件でも失敗があればジョブを失敗扱い（赤表示）にする（成功分はTMAに登録済み）
            if ng_list:
                exit_code = 1
        elif target_action == 'cancel_all':
            cancel_all_reservations(driver, password)
        else:
            raise Exception(f"未対応のactionです: {target_action}")

        if exit_code == 0:
            print("\n=== SUCCESS: 全工程完了 ===")
        else:
            print("\n=== 完了（失敗あり） ===")
        sys.exit(exit_code)

    except Exception as e:
        print(f"\n[!!!] CRITICAL ERROR [!!!]\n{e}")
        take_screenshot(driver, "FATAL_ERROR")
        sys.exit(1)
    finally:
        driver.quit()

if __name__ == "__main__":
    main()
