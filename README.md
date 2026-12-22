# Earthworks Optimization

Data and code for the manuscript **"Earthworks Planning on Planar Sites: Clustered Work Packages and Drainage-Tested Sequencing"** (revised version), submitted to the ASCE *Journal of Construction Engineering and Management*.

N. Milovanović, D. Gavran, S. Fric, V. Ilić, F. Trpčevski, S. Vranjevac, M. Lukić
Faculty of Civil Engineering, University of Belgrade

The case is the earthworks of Zlatibor Airport on a grid of 25-m cells, 336 of which carry earthwork. The allocation moves 341,094 m³ in 331 transports, the transports are grouped into five work packages, and the cells are worked one by one with a drainage test after every step.

## Contents

| File | Description |
|------|-------------|
| `S1_pointvol.csv` | Supplemental Data S1: the two surfaces at the 780 corners of the 25-m grid |
| `S2_gridcell.csv` | Supplemental Data S2: cut and fill volumes and areas of the 714 cells |
| `S3_tools.py` | Supplemental Data S3: haul weighting, allocation by linear programming, work packages (classes `Grid`, `Cost`) |
| `S4_dynamics.py` | Supplemental Data S4: site model, drainage test, face-advance rule, package order (class `SiteModel`) |
| `S5_supplement.pdf` | Supplemental Data S5: three notes on the method and Tables S5.1 to S5.7 |
| `case_zlatibor.py` | The case with its fixed parameters; loads S1 and S2 and runs the pipeline |
| `baselines.py` | The two greedy allocation rules that the linear program is compared with |
| `regression.py`, `regression_reference.json` | Recompute the case and compare every number with the stored reference |
| `make_tables.py`, `make_tables_s5.py`, `tables/` | Write the tables of the paper and of S5 from the stored results |
| `analyses/` | One script per analysis, each with its results file (listed below) |
| `requirements.txt` | Package versions used for the reported numbers |

AutoCAD and GCM++ are not needed: the volumes calculated by GCM++ are in S1 and S2. The one exception is `analyses/review_checks/exact_volumes.py`, which reads the two surfaces from the design drawing. The drawing and the surfaces are not part of this repository; the output of that script is stored in `exact_volumes_output.txt`.

## Reproducing the results

```bash
pip install -r requirements.txt
python regression.py        # recomputes the case and checks it against the reference
python make_tables.py       # Tables 2 and 3 of the paper, Table S5.1
python make_tables_s5.py    # Tables S5.2 to S5.7
```

`regression.py` solves the allocation, forms the packages and runs the sequencing, including the search over the 120 package orders (about one minute on a laptop computer; `--quick` skips the search). It ends with exit code 0 when every number equals the reference. The numbers of Tables 2 and 3 and of the comparison with the greedy rules are in `regression_reference.json`.

The two table scripts read the stored results and write LaTeX files into `tables/`; nothing in the tables is entered by hand. The folder holds the tables of S5; the two tables of the paper are written there when `make_tables.py` is run. To recompute a results file, run its analysis script, for example `python analyses/a9_resolution.py`.

## Analyses

| Script in `analyses/` | Content | Reported in |
|------|-------------|-------------|
| `a1_a2_a4_sequencing.py` | Sequencing rules, the rule with and without the drainage test, machine travel | Table 3 |
| `a7_a8_k_rule.py` | Number of packages: sweep of *k* from 2 to 8 in each regime, package descriptors | Table 2, Table S5.2 |
| `a5_a6_weighting.py` | Pure-distance weighting, clustering without the split at *d*₀, one-at-a-time changes of *d*₀, *C*₂ and *C*₃ | Table S5.3 |
| `a9_resolution.py` | Cells aggregated to 50 m and 75 m | Table S5.4 |
| `a10_scalability.py` | Size and solution time of the linear program on enlarged problems | Table S5.5 |
| `a13_terrain.py` | 21 synthetic terrains and perturbed versions of the case, through the whole pipeline | Table S5.6 |
| `a15_li_lu.py` | The two-step method of Li and Lu (2019) run on the case | Table S5.7 and Note 3 of S5 |
| `a16_sink_causes.py` | Why a state has a sink: every sink of every state put in one class | Reasons for a forced step in the Methodology |
| `review_checks/grid_12p5_causes.py` | The case on a 12.5-m grid, with the cell volumes calculated anew on that grid (uses `grid_12p5_sinks.py` and the two `zlat5-dedup-12.5m-102x28` files) | Caption of Table S5.4 |
| `review_checks/exact_volumes.py` | Cut and fill from the two triangulated surfaces sampled every 0.5 m (needs the design drawing, which is not in this repository; the output is stored in `exact_volumes_output.txt`) | Accuracy of the cell volumes in the Methodology |

## Parameters of the case

`d0 = 100` m, `C1 = 0.03`, `C2 = 0.015`, `C3 = 5`. The weights are relative and carry no monetary unit. The transports are grouped into three short-haul and two long-haul packages (k-means, `random_state` 0 and 1). No swell or shrinkage factor is applied: cut and fill are geometric volumes between the two surfaces.

## Data

Coordinates are local, in meters, with X along the runway axis (0 to 1,275) and Y across it (0 to 350).

* `S1_pointvol.csv`: one row per grid corner. `ELEV1` is the design surface, `ELEV2` the existing terrain, `DELEV` their difference.
* `S2_gridcell.csv`: one row per cell, with X and Y at the cell center. `CUT` (stored negative) and `FILL` are in cubic meters, `AREACUT` and `AREAFILL` in square meters, and `SUM = FILL + CUT`.

The total cut is 344,597 m³ and the total fill 348,635 m³.

## Changes since the first submission

The files of the first submission are in the history of this repository (commit `c2abddb` of 2 July 2026). The revision corrected two errors in them:

1. **Surfaces interchanged in the sequencing.** `S4_dynamics.py` used the existing terrain where the design surface was intended, so the drainage test could not reject a candidate. The sequencing results of the first submission are not valid.
2. **Volumes counted twice over the paved areas.** The design drawing held duplicated faces over the runway, the taxiways and the apron, so the volumes in S1 and S2 were too large (cut 489,149 m³ and fill 375,602 m³, against 344,597 m³ and 348,635 m³ now). The bulking factor of 1.25, which the first submission needed to balance cut and fill, is no longer applied.

Other changes: the linear program is written over cut and fill cells only, and a second linear program selects one of its optimal solutions in a fixed way; the number of packages follows a stated rule (the mean silhouette in each regime); the long-haul rate is `C2 = 0.015` instead of 0.05; the sequencing covers the whole site and all five packages; and the indicative monetary figures were removed.

## Requirements

Python 3 with the packages in `requirements.txt` (`numpy`, `scipy`, `pandas`, `scikit-learn`, `matplotlib`, `seaborn`). The reported numbers were computed with the versions listed there under Python 3.14.

## Citation

If you use this code, please cite the paper (the full reference will be added upon publication).

## Acknowledgments

Supported by the RESAFE project No. 7051, funded by the Science Fund of the Republic of Serbia under the PRISMA program (2024–2026).
