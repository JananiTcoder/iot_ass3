import pickle
import numpy as np
import pandas as pd
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH   = os.path.join(BASE_DIR, "../ml/earthquake_model.pkl")
ENCODER_PATH = os.path.join(BASE_DIR, "../ml/label_encoder.pkl")

# Load once at startup
with open(MODEL_PATH, "rb") as f:
    model = pickle.load(f)

with open(ENCODER_PATH, "rb") as f:
    label_encoder = pickle.load(f)

def predict_earthquake_alert(magnitude: float, depth: float, cdi: float, mmi: float, sig: float):
    return predict_alert(magnitude, depth, cdi, mmi, sig)

def predict_alert(magnitude: float, depth: float, cdi: float, mmi: float, sig: float):
    """
    Predict earthquake alert level from features.
    Returns: (alert_label, confidence%, {class: prob})
    """
    features = pd.DataFrame([[magnitude, depth, cdi, mmi, sig]],
                            columns=["magnitude","depth","cdi","mmi","sig"])
    pred_encoded   = model.predict(features)[0]
    pred_proba     = model.predict_proba(features)[0]
    alert_label    = label_encoder.inverse_transform([pred_encoded])[0]
    confidence     = round(float(pred_proba.max()) * 100, 2)

    probabilities = {
        label_encoder.inverse_transform([i])[0]: round(float(p) * 100, 2)
        for i, p in enumerate(pred_proba)
    }
    return alert_label, confidence, probabilities
