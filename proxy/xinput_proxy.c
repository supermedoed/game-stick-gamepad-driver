/*
 * xinput1_3.dll — прокси-обёртка XInput для драйвера Betop BFM (Game Stick).
 *
 * Кладётся в папку игры вместо оригинального xinput1_3.dll (оригинал сохраняется как
 * xinput1_3.dll.orig). Прозрачно передаёт все вызовы настоящему системному
 * C:\Windows\System32\xinput1_3.dll, но для слота 0 (XInput user index 0) подставляет
 * состояние виртуального Xbox 360-контроллера из разделяемой памяти, которую пишет
 * драйвер (driver.py, режим "xinput").
 *
 * Разделяемая память:  Local\DS_Betop_XInput_v1  (64 байта, см. SharedXInput).
 * Если драйвер не запущен / не подключён / данные устарели (heartbeat), прокси
 * работает как обычный системный xinput1_3.dll.
 *
 * Сборка (MinGW-w64 x86_64):
 *   gcc -shared -O2 -Wall -Wextra -static-libgcc -o xinput1_3.dll xinput_proxy.c xinput_proxy.def
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <string.h>

#define DSIX_MAGIC            0x44534958u   /* 'X' 'I' 'S' 'D' в little-endian */
#define DSIX_VERSION          1u
#define DSIX_MAP_NAME         L"Local\\DS_Betop_XInput_v1"
#define DSIX_WRITER_PID       0u
#define DSIX_HEARTBEAT_MS     1500u

#define DSIX_ERROR_SUCCESS               0u
#define DSIX_ERROR_EMPTY                 271u
#define DSIX_ERROR_DEVICE_NOT_CONNECTED  1167u

/* XINPUT_GAMEPAD_* */
#define XG_DPAD_UP        0x0001u
#define XG_DPAD_DOWN      0x0002u
#define XG_DPAD_LEFT      0x0004u
#define XG_DPAD_RIGHT     0x0008u
#define XG_START          0x0010u
#define XG_BACK           0x0020u
#define XG_LEFT_THUMB     0x0040u
#define XG_RIGHT_THUMB    0x0080u
#define XG_LEFT_SHOULDER  0x0100u
#define XG_RIGHT_SHOULDER 0x0200u
#define XG_GUIDE          0x0400u
#define XG_A              0x1000u
#define XG_B              0x2000u
#define XG_X              0x4000u
#define XG_Y              0x8000u
#define XG_ALL_BUTTONS    0xF3FFu

/* Формат разделяемой памяти — должен совпадать с SharedXInputState в driver.py */
#pragma pack(push, 1)
typedef struct {
    uint32_t magic;        /* DSIX_MAGIC */
    uint32_t version;      /* DSIX_VERSION */
    volatile uint32_t seq; /* seqlock: нечётное = идёт запись */
    uint32_t connected;    /* 1 = драйвер активен, виртуальный геймпад подключён */
    uint32_t packet;       /* номер пакета XInput (меняется при изменении состояния) */
    uint32_t buttons;      /* XINPUT_GAMEPAD_* битовая маска */
    uint8_t  lt, rt;       /* триггеры 0..255 */
    uint8_t  pad[2];
    int32_t  lx, ly, rx, ry; /* стики -32768..32767 */
    uint32_t pid;          /* PID процесса-драйвера */
    volatile uint32_t heartbeat; /* GetTickCount() драйвера при последнем обновлении */
    uint32_t reserved[3];
} SharedXInput;
#pragma pack(pop)

/* Структуры XInput (совместимы с xinput.h) */
typedef struct {
    WORD  wButtons;
    BYTE  bLeftTrigger;
    BYTE  bRightTrigger;
    SHORT sThumbLX;
    SHORT sThumbLY;
    SHORT sThumbRX;
    SHORT sThumbRY;
} XINPUT_GAMEPAD;

typedef struct {
    DWORD          dwPacketNumber;
    XINPUT_GAMEPAD Gamepad;
} XINPUT_STATE;

typedef struct {
    WORD wLeftMotorSpeed;
    WORD wRightMotorSpeed;
} XINPUT_VIBRATION;

typedef struct {
    BYTE              Type;
    BYTE              SubType;
    WORD              Flags;
    XINPUT_GAMEPAD    Gamepad;
    XINPUT_VIBRATION  Vibration;
} XINPUT_CAPABILITIES;

typedef struct {
    BYTE BatteryType;
    BYTE BatteryLevel;
} XINPUT_BATTERY_INFORMATION;

typedef struct {
    WORD  VirtualKey;
    WCHAR Unicode;
    WORD  Flags;
    BYTE  UserIndex;
    BYTE  HidCode;
} XINPUT_KEYSTROKE;   /* 8 байт */

/* Метка, по которой установщик драйвера отличает наш прокси от оригинального xinput1_3.dll */
static const char DSIX_MARKER[] = "DS_BETOP_XINPUT_PROXY_V1";

static HMODULE g_real = NULL;
static volatile LONG g_enabled = 1;
static HANDLE g_map = NULL;
static SharedXInput *g_view = NULL;
static DWORD g_next_open_try = 0;
static SharedXInput g_last_valid;   /* последнее удачно прочитанное состояние */
static int g_have_last = 0;

static void marker_keep(void)
{
    volatile const char *p = DSIX_MARKER;
    (void)*p;
}

static void ensure_real(void)
{
    WCHAR dir[MAX_PATH];
    UINT n;

    if (g_real)
        return;
    n = GetSystemDirectoryW(dir, MAX_PATH);
    if (n > 0 && n < MAX_PATH - 20) {
        wcscat(dir, L"\\xinput1_3.dll");
        g_real = LoadLibraryW(dir);
    }
}

static FARPROC real_proc(const char *name)
{
    ensure_real();
    return g_real ? GetProcAddress(g_real, name) : NULL;
}

static FARPROC real_proc_ord(int ord)
{
    ensure_real();
    return g_real ? GetProcAddress(g_real, (LPCSTR)(ULONG_PTR)ord) : NULL;
}

/*
 * Читает актуальное состояние виртуального геймпада. 1 = есть валидные данные.
 *
 * Важно: кратковременная коллизия с писателем (seq нечётный / изменился во время чтения)
 * НЕ должна приводить к откату на системный XInput и ложному «контроллер отключён» (1167) —
 * иначе игра может на мгновение решить, что геймпад выдернули (это проявлялось как
 * периодические «зависания»/застревания ввода). Поэтому:
 *   1) несколько раз пробуем прочитать seqlock;
 *   2) если не вышло — отдаём последнее удачно прочитанное состояние, если heartbeat свежий;
 *   3) откат к системному XInput — только если драйвера нет / connected=0 / heartbeat устарел.
 */
static int read_shared(SharedXInput *out, DWORD now)
{
    int i;

    if (!g_view) {
        HANDLE h;
        void *p;

        if ((int32_t)(now - g_next_open_try) < 0)
            return 0;
        g_next_open_try = now + 500;
        h = OpenFileMappingW(FILE_MAP_READ, FALSE, DSIX_MAP_NAME);
        if (!h)
            return 0;
        p = MapViewOfFile(h, FILE_MAP_READ, 0, 0, sizeof(SharedXInput));
        if (!p) {
            CloseHandle(h);
            return 0;
        }
        g_map = h;
        g_view = (SharedXInput *)p;
    }

    for (i = 0; i < 64; i++) {
        uint32_t s1 = g_view->seq;
        uint32_t s2;
        SharedXInput tmp;

        if (s1 & 1u) {
            if ((i & 7) == 7)
                SwitchToThread();
            continue;
        }
        __sync_synchronize();
        memcpy(&tmp, (const void *)g_view, sizeof(tmp));
        __sync_synchronize();
        s2 = g_view->seq;
        if (s1 != s2)
            continue;

        if (tmp.magic != DSIX_MAGIC || tmp.version != DSIX_VERSION) {
            g_have_last = 0;
            return 0;
        }
        if (!tmp.connected) {
            g_have_last = 0;
            return 0;
        }
        if ((uint32_t)(now - tmp.heartbeat) > DSIX_HEARTBEAT_MS)
            return 0; /* драйвер не запущен или завис: откат к системному XInput */
        g_last_valid = tmp;
        g_have_last = 1;
        *out = tmp;
        return 1;
    }

    if (g_have_last && (uint32_t)(now - g_last_valid.heartbeat) <= DSIX_HEARTBEAT_MS) {
        *out = g_last_valid;
        return 1;
    }
    return 0;
}

static void fill_state(const SharedXInput *sh, XINPUT_STATE *pState)
{
    ZeroMemory(pState, sizeof(*pState));
    pState->dwPacketNumber = sh->packet;
    if (InterlockedCompareExchange(&g_enabled, 0, 0)) {
        pState->Gamepad.wButtons      = (WORD)(sh->buttons & 0xFFFFu);
        pState->Gamepad.bLeftTrigger  = sh->lt;
        pState->Gamepad.bRightTrigger = sh->rt;
        pState->Gamepad.sThumbLX      = (SHORT)sh->lx;
        pState->Gamepad.sThumbLY      = (SHORT)sh->ly;
        pState->Gamepad.sThumbRX      = (SHORT)sh->rx;
        pState->Gamepad.sThumbRY      = (SHORT)sh->ry;
    }
}

/* ------------------------------------------------------------------ */
/* Экспортируемые функции XInput                                      */
/* ------------------------------------------------------------------ */

DWORD WINAPI XInputGetState(DWORD dwUserIndex, XINPUT_STATE *pState)
{
    typedef DWORD (WINAPI *PFN)(DWORD, XINPUT_STATE *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && pState != NULL && read_shared(&sh, GetTickCount())) {
        fill_state(&sh, pState);
        return DSIX_ERROR_SUCCESS;
    }
    fn = (PFN)real_proc("XInputGetState");
    return fn ? fn(dwUserIndex, pState) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

/* Неофициальная функция (ordinal 100): как XInputGetState, но с битом Guide (0x0400) */
DWORD WINAPI XInputGetStateEx(DWORD dwUserIndex, XINPUT_STATE *pState)
{
    typedef DWORD (WINAPI *PFN)(DWORD, XINPUT_STATE *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && pState != NULL && read_shared(&sh, GetTickCount())) {
        fill_state(&sh, pState);
        return DSIX_ERROR_SUCCESS;
    }
    fn = (PFN)real_proc_ord(100);
    if (!fn)
        fn = (PFN)real_proc("XInputGetState");
    return fn ? fn(dwUserIndex, pState) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputSetState(DWORD dwUserIndex, XINPUT_VIBRATION *pVibration)
{
    typedef DWORD (WINAPI *PFN)(DWORD, XINPUT_VIBRATION *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && pVibration != NULL && read_shared(&sh, GetTickCount()))
        return DSIX_ERROR_SUCCESS; /* вибрация для виртуального геймпада не используется */
    fn = (PFN)real_proc("XInputSetState");
    return fn ? fn(dwUserIndex, pVibration) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputGetCapabilities(DWORD dwUserIndex, DWORD dwFlags, XINPUT_CAPABILITIES *pCapabilities)
{
    typedef DWORD (WINAPI *PFN)(DWORD, DWORD, XINPUT_CAPABILITIES *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && pCapabilities != NULL && read_shared(&sh, GetTickCount())) {
        ZeroMemory(pCapabilities, sizeof(*pCapabilities));
        pCapabilities->Type                  = 1; /* XINPUT_DEVTYPE_GAMEPAD */
        pCapabilities->SubType               = 1; /* XINPUT_DEVSUBTYPE_GAMEPAD */
        pCapabilities->Flags                 = 0;
        pCapabilities->Gamepad.wButtons      = (WORD)XG_ALL_BUTTONS;
        pCapabilities->Gamepad.bLeftTrigger  = 0xFF;
        pCapabilities->Gamepad.bRightTrigger = 0xFF;
        pCapabilities->Gamepad.sThumbLX      = (SHORT)0xFFC0;
        pCapabilities->Gamepad.sThumbLY      = (SHORT)0xFFC0;
        pCapabilities->Gamepad.sThumbRX      = (SHORT)0xFFC0;
        pCapabilities->Gamepad.sThumbRY      = (SHORT)0xFFC0;
        pCapabilities->Vibration.wLeftMotorSpeed  = 0xFF;
        pCapabilities->Vibration.wRightMotorSpeed = 0xFF;
        return DSIX_ERROR_SUCCESS;
    }
    fn = (PFN)real_proc("XInputGetCapabilities");
    return fn ? fn(dwUserIndex, dwFlags, pCapabilities) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

void WINAPI XInputEnable(BOOL enable)
{
    typedef void (WINAPI *PFN)(BOOL);
    PFN fn;

    InterlockedExchange(&g_enabled, enable ? 1 : 0);
    fn = (PFN)real_proc("XInputEnable");
    if (fn)
        fn(enable);
}

DWORD WINAPI XInputGetBatteryInformation(DWORD dwUserIndex, BYTE devType,
                                         XINPUT_BATTERY_INFORMATION *pBatteryInformation)
{
    typedef DWORD (WINAPI *PFN)(DWORD, BYTE, XINPUT_BATTERY_INFORMATION *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && pBatteryInformation != NULL && read_shared(&sh, GetTickCount())) {
        pBatteryInformation->BatteryType  = 1; /* BATTERY_TYPE_WIRED */
        pBatteryInformation->BatteryLevel = 3; /* BATTERY_LEVEL_FULL */
        return DSIX_ERROR_SUCCESS;
    }
    fn = (PFN)real_proc("XInputGetBatteryInformation");
    return fn ? fn(dwUserIndex, devType, pBatteryInformation) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputGetKeystroke(DWORD dwUserIndex, DWORD dwReserved, void *pKeystroke)
{
    typedef DWORD (WINAPI *PFN)(DWORD, DWORD, void *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && read_shared(&sh, GetTickCount())) {
        if (pKeystroke)
            ZeroMemory(pKeystroke, sizeof(XINPUT_KEYSTROKE));   /* ровно 8 байт, не больше! */
        return DSIX_ERROR_EMPTY;
    }
    fn = (PFN)real_proc("XInputGetKeystroke");
    return fn ? fn(dwUserIndex, dwReserved, pKeystroke) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputGetDSoundAudioDeviceGuids(DWORD dwUserIndex, GUID *pDSoundRenderGuid, GUID *pDSoundCaptureGuid)
{
    typedef DWORD (WINAPI *PFN)(DWORD, GUID *, GUID *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && read_shared(&sh, GetTickCount())) {
        if (pDSoundRenderGuid)
            ZeroMemory(pDSoundRenderGuid, sizeof(GUID));
        if (pDSoundCaptureGuid)
            ZeroMemory(pDSoundCaptureGuid, sizeof(GUID));
        return DSIX_ERROR_DEVICE_NOT_CONNECTED;
    }
    fn = (PFN)real_proc("XInputGetDSoundAudioDeviceGuids");
    return fn ? fn(dwUserIndex, pDSoundRenderGuid, pDSoundCaptureGuid) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputWaitForGuideButton(DWORD dwUserIndex, DWORD dwFlag, void *pVoid)
{
    typedef DWORD (WINAPI *PFN)(DWORD, DWORD, void *);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && read_shared(&sh, GetTickCount()))
        return DSIX_ERROR_SUCCESS;
    fn = (PFN)real_proc_ord(101);
    return fn ? fn(dwUserIndex, dwFlag, pVoid) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputCancelGuideButtonWait(DWORD dwUserIndex)
{
    typedef DWORD (WINAPI *PFN)(DWORD);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && read_shared(&sh, GetTickCount()))
        return DSIX_ERROR_SUCCESS;
    fn = (PFN)real_proc_ord(102);
    return fn ? fn(dwUserIndex) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

DWORD WINAPI XInputPowerOffController(DWORD dwUserIndex)
{
    typedef DWORD (WINAPI *PFN)(DWORD);
    SharedXInput sh;
    PFN fn;

    if (dwUserIndex == 0 && read_shared(&sh, GetTickCount()))
        return DSIX_ERROR_SUCCESS;
    fn = (PFN)real_proc_ord(103);
    return fn ? fn(dwUserIndex) : DSIX_ERROR_DEVICE_NOT_CONNECTED;
}

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hinst);
        marker_keep();
    } else if (reason == DLL_PROCESS_DETACH) {
        if (g_view) {
            UnmapViewOfFile(g_view);
            g_view = NULL;
        }
        if (g_map) {
            CloseHandle(g_map);
            g_map = NULL;
        }
    }
    return TRUE;
}
