BASE_DIR = "/home/pi/bitirme_app"

WEIGHTS = f"{BASE_DIR}/models/tum_yirticilar_best.onnx"
DATA    = f"{BASE_DIR}/models/yirticilar.yaml"

IMG_SZ  = 416
CONF_TH = 0.35
IOU_TH  = 0.45

DEVICE  = "cpu"
DNN     = True

CAM_SIZE = (640, 480)
SAVE_BASE_DIR = f"{BASE_DIR}/media"
DB_PATH = f"{BASE_DIR}/data.db"

ANIMALS = ["kurt", "domuz", "ayi", "tilki", "sansar", "cakal"]
