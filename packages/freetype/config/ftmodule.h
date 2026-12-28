/*
 * Minimal FreeType2 module list for OS01 (FONT-2).
 * Enabled: base (implicit), autofit (with CJK), truetype (bytecode),
 *          cff, psaux, psnames, pshinter, sfnt, smooth.
 * Disabled: standalone type1, cid, hvf, pfr, t42, winfnt, pcf, bdf,
 *           raster1, sdf, bitmap_sdf, svg.
 */
FT_USE_MODULE( FT_Module_Class, autofit_module_class )
FT_USE_MODULE( FT_Driver_ClassRec, tt_driver_class )
FT_USE_MODULE( FT_Driver_ClassRec, cff_driver_class )
FT_USE_MODULE( FT_Module_Class, psaux_module_class )
FT_USE_MODULE( FT_Module_Class, psnames_module_class )
FT_USE_MODULE( FT_Module_Class, pshinter_module_class )
FT_USE_MODULE( FT_Module_Class, sfnt_module_class )
FT_USE_MODULE( FT_Renderer_Class, ft_smooth_renderer_class )
/* EOF */
