//! Trains our network on the positions made by `datagen`. Everything is written here:
//! forward pass, gradients, the Adam rule and the conversion to whole numbers.
//!
//! trainer DATA_FOLDER OUT_FOLDER THREADS EPOCHS
//!
//! A checkpoint is saved every few minutes and the last three are kept. Starting again
//! continues from the newest one that is whole.

const HIDDEN: usize = 256;

include!("../training/trainer.rs");
