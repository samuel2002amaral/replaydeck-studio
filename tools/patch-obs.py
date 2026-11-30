"""Ajustes no MOTOR (código do OBS) usado pelo ReplayDeck Studio.

Uso: python tools/patch-obs.py <pasta do obs> <pasta deste repositório>

O motor é compilado uma vez e guardado; qualquer mudança neste arquivo faz o GitHub recompilá-lo.
O programa em si (pasta app/) é compilado à parte, contra o motor guardado.
"""
import pathlib
import sys

obs = pathlib.Path(sys.argv[1]).resolve()
repo = pathlib.Path(sys.argv[2]).resolve()


# Câmera (win-dshow): a procura de dispositivos do DirectShow leva segundos quando há muitas câmeras
# (virtuais, placas de captura). O plugin original procura tudo de novo ao montar as opções E de novo
# ao ligar a câmera. Aqui todo mundo recebe a última lista na hora e ela é atualizada em segundo plano.
dshow = obs / "plugins" / "win-dshow" / "win-dshow.cpp"
if dshow.exists():
    t = dshow.read_text(encoding="utf-8")
    helper = """#include <atomic>
#include <chrono>
#include <mutex>
#include <thread>
/* ReplayDeck Studio: lista de dispositivos guardada. Quem pede recebe a última lista NA HORA;
 * se ela tem mais de 30 s, uma nova procura roda em segundo plano para a próxima vez.
 * Só a primeiríssima procura (feita em segundo plano pelo programa ao abrir) espera. */
struct RdsEnumState {
	std::mutex m;
	std::vector<VideoDevice> devices;
	uint64_t time = 0;
	std::atomic<bool> busy{false};
	~RdsEnumState()
	{
		/* ao fechar, espera uma procura em andamento terminar (no máximo 15 s) */
		for (int i = 0; busy && i < 150; i++)
			std::this_thread::sleep_for(std::chrono::milliseconds(100));
	}
};
static RdsEnumState rdsEnum;

static void RdsEnumNow(std::vector<VideoDevice> &out)
{
	const uint64_t t0 = os_gettime_ns();
	Device::EnumVideoDevices(out);
	blog(LOG_INFO, "[rds] procura de câmeras: %zu dispositivos em %llu ms", out.size(),
	     (unsigned long long)((os_gettime_ns() - t0) / 1000000));
}

static void RdsEnumVideoDevicesCached(std::vector<VideoDevice> &out)
{
	std::unique_lock<std::mutex> lock(rdsEnum.m);
	if (!rdsEnum.time) {
		std::vector<VideoDevice> fresh;
		lock.unlock();
		RdsEnumNow(fresh);
		lock.lock();
		rdsEnum.devices = fresh;
		rdsEnum.time = os_gettime_ns();
	} else if (os_gettime_ns() - rdsEnum.time > 30000000000ULL && !rdsEnum.busy) {
		rdsEnum.busy = true;
		std::thread([] {
			const HRESULT com = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
			std::vector<VideoDevice> fresh;
			RdsEnumNow(fresh);
			if (SUCCEEDED(com))
				CoUninitialize();
			{
				std::lock_guard<std::mutex> l(rdsEnum.m);
				rdsEnum.devices = fresh;
				rdsEnum.time = os_gettime_ns();
			}
			rdsEnum.busy = false;
		}).detach();
	}
	out = rdsEnum.devices;
}

"""
    anchor = "bool DShowInput::UpdateVideoConfig(obs_data_t *settings)"
    if t.count(anchor) != 1:
        sys.exit("patch-obs: win-dshow mudou (UpdateVideoConfig)")
    t = t.replace(anchor, helper + anchor)
    for old, new in (
        ("Device::EnumVideoDevices(data.devices);", "RdsEnumVideoDevicesCached(data.devices);"),
        ("Device::EnumVideoDevices(data->devices);", "RdsEnumVideoDevicesCached(data->devices);"),
    ):
        if t.count(old) != 1:
            sys.exit(f"patch-obs: win-dshow mudou ({old})")
        t = t.replace(old, new)
    dshow.write_text(t, encoding="utf-8")
    print("patch-obs: win-dshow com procura de dispositivos reaproveitada")


# Câmera virtual: aparece nos outros programas (Zoom, navegador, WhatsApp) como "ReplayDeck Studio".
# O identificador (GUID) também é próprio (RDS_VIRTUALCAM_GUID no workflow): não briga com a câmera
# virtual do OBS, se ele estiver instalado no mesmo PC.
vcam = obs / "plugins" / "win-dshow" / "virtualcam-module" / "virtualcam-module.cpp"
if vcam.exists():
    t = vcam.read_text(encoding="utf-8")
    if t.count('L"OBS Virtual Camera"') != 2:
        sys.exit("patch-obs: virtualcam-module mudou (nome da câmera)")
    t = t.replace('L"OBS Virtual Camera"', 'L"ReplayDeck Studio"')
    vcam.write_text(t, encoding="utf-8")
    print("patch-obs: câmera virtual com o nome ReplayDeck Studio")

# A saída da câmera virtual só era criada se ela JÁ estivesse instalada no Windows quando o motor
# abre. O programa instala na primeira vez que o operador liga a câmera; então a saída existe sempre.
plug = obs / "plugins" / "win-dshow" / "dshow-plugin.cpp"
if plug.exists():
    t = plug.read_text(encoding="utf-8")
    old = "\tif (vcam_installed(false)) {\n\t\tobs_register_output(&virtualcam_info);\n\t}\n"
    if t.count(old) != 1:
        sys.exit("patch-obs: dshow-plugin mudou (registro da câmera virtual)")
    t = t.replace(old, "\t(void)vcam_installed;\n\tobs_register_output(&virtualcam_info); /* ReplayDeck Studio */\n")
    plug.write_text(t, encoding="utf-8")
    print("patch-obs: câmera virtual sempre disponível")

# Intel Quick Sync (obs-qsv11): o replay grava cada quadro inteiro (só quadros-chave), para o VAR abrir
# qualquer quadro na hora. O plugin original só aceita um quadro-chave a cada 1 s ou mais, e guarda a taxa
# em 16 bits (até 65 Mbps); o replay usa até 220 Mbps. Com "rds_intra" ligado: GOP de 1 quadro, todo
# quadro IDR e a taxa alta com o multiplicador do próprio Quick Sync. Sem "rds_intra" nada muda.
qsv = obs / "plugins" / "obs-qsv11"
if (qsv / "obs-qsv11.c").exists():
    def qsv_patch(name, old, new, what):
        p = qsv / name
        t = p.read_text(encoding="utf-8")
        if t.count(old) != 1:
            sys.exit(f"patch-obs: obs-qsv11 mudou ({name}: {what})")
        p.write_text(t.replace(old, new), encoding="utf-8")

    qsv_patch("QSV_Encoder.h", "\tbool bRepeatHeaders;\n} qsv_param_t;",
              "\tbool bRepeatHeaders;\n\tbool bRdsIntra;   /* ReplayDeck: só quadros-chave */\n"
              "\tmfxU32 nRdsKbps;  /* ReplayDeck: taxa sem o limite de 16 bits */\n} qsv_param_t;", "qsv_param_t")
    qsv_patch("obs-qsv11.c", "\tobsqsv->params.bRepeatHeaders = repeat_headers;\n",
              "\tobsqsv->params.bRepeatHeaders = repeat_headers;\n"
              "\tobsqsv->params.bRdsIntra = obs_data_get_bool(settings, \"rds_intra\"); /* ReplayDeck */\n"
              "\tobsqsv->params.nRdsKbps = target_bitrate > 0 ? (mfxU32)target_bitrate : 0;\n", "update_params")
    qsv_patch("QSV_Encoder_Internal.cpp", "\tmemset(&m_co2, 0, sizeof(mfxExtCodingOption2));\n",
              """\t/* ReplayDeck: só quadros-chave, todos IDR; taxa alta com o multiplicador */
\tif (pParams->bRdsIntra) {
\t\tm_mfxEncParams.mfx.GopPicSize = 1;
\t\tm_mfxEncParams.mfx.GopRefDist = 1;
\t\tm_mfxEncParams.mfx.IdrInterval = codec == QSV_CODEC_HEVC ? 1 : 0;
\t\tif (pParams->nRateControl == MFX_RATECONTROL_CBR && pParams->nRdsKbps > 0) {
\t\t\tconst mfxU32 kbps = pParams->nRdsKbps;
\t\t\tconst mfxU16 mult = (mfxU16)(kbps / 60000 + 1);
\t\t\tm_mfxEncParams.mfx.BRCParamMultiplier = mult;
\t\t\tm_mfxEncParams.mfx.TargetKbps = (mfxU16)(kbps / mult);
\t\t\tm_mfxEncParams.mfx.BufferSizeInKB = (mfxU16)(kbps / 8 / mult);
\t\t\tm_mfxEncParams.mfx.InitialDelayInKB = (mfxU16)(kbps / 16 / mult);
\t\t}
\t}

\tmemset(&m_co2, 0, sizeof(mfxExtCodingOption2));
""", "GopPicSize")
    # a janela deslizante do controle de taxa usa a taxa de 16 bits; quadros-chave não precisam dela
    qsv_patch("QSV_Encoder_Internal.cpp", "\tif (HasOptimizedBRCSupport(platform, m_ver, pParams->nRateControl)) {\n\t\tmemset(&m_co3",
              "\tif (!pParams->bRdsIntra && HasOptimizedBRCSupport(platform, m_ver, pParams->nRateControl)) {\n\t\tmemset(&m_co3",
              "co3")
    print("patch-obs: Quick Sync com gravação só de quadros-chave (replay)")
