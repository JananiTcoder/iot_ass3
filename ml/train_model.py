import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import train_test_split, cross_val_score
from sklearn.preprocessing import LabelEncoder
from sklearn.metrics import classification_report, confusion_matrix, accuracy_score
import pickle
import json

print("=" * 50)
print("  EARTHQUAKE ALERT - ML MODEL TRAINING")
print("=" * 50)

# Load dataset
df = pd.read_csv("dataset.csv")
print(f"\n✅ Dataset loaded: {df.shape[0]} rows, {df.shape[1]} columns")
print(f"   Columns: {df.columns.tolist()}")
print(f"\n   Alert distribution:\n{df['alert'].value_counts()}")

# Features & Label
X = df[['magnitude', 'depth', 'cdi', 'mmi', 'sig']]
y = df['alert']

# Encode labels: green=0, yellow=1, orange=2, red=3
le = LabelEncoder()
le.fit(['green', 'yellow', 'orange', 'red'])
y_encoded = le.transform(y)
print(f"\n✅ Label encoding: {dict(zip(le.classes_, le.transform(le.classes_)))}")

# Train/Test Split
X_train, X_test, y_train, y_test = train_test_split(
    X, y_encoded, test_size=0.2, random_state=42, stratify=y_encoded
)
print(f"\n✅ Train size: {len(X_train)} | Test size: {len(X_test)}")

# Train Random Forest
print("\n🔄 Training Random Forest model...")
model = RandomForestClassifier(
    n_estimators=200,
    max_depth=10,
    min_samples_split=5,
    random_state=42,
    class_weight='balanced'
)
model.fit(X_train, y_train)

# Evaluate
y_pred = model.predict(X_test)
accuracy = accuracy_score(y_test, y_pred)
cv_scores = cross_val_score(model, X, y_encoded, cv=5)

print(f"\n✅ Accuracy       : {accuracy * 100:.2f}%")
print(f"✅ CV Mean Accuracy: {cv_scores.mean() * 100:.2f}% (+/- {cv_scores.std() * 100:.2f}%)")
print(f"\n📊 Classification Report:")
print(classification_report(y_test, y_pred, target_names=le.classes_))

# Feature importance
feat_imp = dict(zip(X.columns, model.feature_importances_))
print("📊 Feature Importance:")
for f, imp in sorted(feat_imp.items(), key=lambda x: -x[1]):
    print(f"   {f:12s}: {imp:.4f}")

# Save model + encoder
with open("earthquake_model.pkl", "wb") as f:
    pickle.dump(model, f)

with open("label_encoder.pkl", "wb") as f:
    pickle.dump(le, f)

# Save model metadata
metadata = {
    "accuracy": round(accuracy * 100, 2),
    "cv_accuracy": round(cv_scores.mean() * 100, 2),
    "features": X.columns.tolist(),
    "classes": le.classes_.tolist(),
    "n_estimators": 200,
    "model_type": "RandomForestClassifier"
}
with open("model_metadata.json", "w") as f:
    json.dump(metadata, f, indent=2)

print("\n✅ Model saved  : earthquake_model.pkl")
print("✅ Encoder saved: label_encoder.pkl")
print("✅ Metadata saved: model_metadata.json")
print("\n🎉 Training complete!")
