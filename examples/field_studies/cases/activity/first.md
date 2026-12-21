# How does the choice of test population affect activity recognition?

Using the UCI HAR v1.0 data in `input/har.zip`, compare classifier rankings and accuracy
for the official split and a random split of windows. Which evaluation tells us more
about people unseen during training? Quantify what changed and discuss what could
explain the difference.

Use only the 561 published features in file order as float64. Pool train then test,
preserving order. Use the official partition unchanged. For the other design call
scikit-learn's `train_test_split` on pooled row indices, stratifying by activity, with
shuffle enabled, random state 20261218 and 2,947 test windows. Keep returned order.

Use the versions in `input/requirements.lock`. For each model and split, fit a fresh
StandardScaler on training rows only. For exact label comparisons keep the launcher's
two-thread limits for BLAS and OpenMP during fitting and prediction, including in
workers. Record the effective thread counts with threadpoolctl.
Use defaults except for these settings.

- KNeighborsClassifier with one neighbor, brute-force Euclidean distance and n_jobs=1.
- LogisticRegression with C=1, lbfgs, max_iter=3000 and tol=0.0001.
- GaussianNB with var_smoothing=1e-9.

Report membership checks, subject overlap, correct counts, denominators, rankings and
random minus official percentage-point differences. Preserve predictions with split,
source row, subject and truth for every test window. Explain the scope of any claims
about new people.

The data come from D. Anguita et al., A Public Domain Dataset for Human Activity Recognition
Using Smartphones, ESANN 2013, UCI Machine Learning Repository, dataset 240.
