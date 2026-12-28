/*
 * Memory-only FreeType2 system interface for OS01 (FONT-2).
 * No file streams (fopen/fread/fseek) are referenced.
 */
#include <ft2build.h>
#include FT_CONFIG_CONFIG_H
#include <freetype/internal/ftstream.h>
#include <freetype/internal/ftobjs.h>
#include <freetype/ftsystem.h>
#include <freetype/fterrors.h>
#include <freetype/fttypes.h>

#include <stdlib.h>

FT_CALLBACK_DEF( void* )
ft_alloc( FT_Memory  memory,
          long       size )
{
  FT_UNUSED( memory );
  if ( size < 0 )
    return NULL;
  return malloc( (size_t)size );
}

FT_CALLBACK_DEF( void* )
ft_realloc( FT_Memory  memory,
            long       cur_size,
            long       new_size,
            void*      block )
{
  FT_UNUSED( memory );
  FT_UNUSED( cur_size );
  if ( new_size < 0 )
    return NULL;
  return realloc( block, (size_t)new_size );
}

FT_CALLBACK_DEF( void )
ft_free( FT_Memory  memory,
         void*      block )
{
  FT_UNUSED( memory );
  free( block );
}

FT_BASE_DEF( FT_Error )
FT_Stream_Open( FT_Stream    stream,
                const char*  filepathname )
{
  FT_UNUSED( stream );
  FT_UNUSED( filepathname );
  return FT_Err_Cannot_Open_Resource;
}

FT_BASE_DEF( FT_Memory )
FT_New_Memory( void )
{
  FT_Memory  memory;

  memory = (FT_Memory)malloc( sizeof ( *memory ) );
  if ( memory )
  {
    memory->user    = NULL;
    memory->alloc   = ft_alloc;
    memory->realloc = ft_realloc;
    memory->free    = ft_free;
  }

  return memory;
}

FT_BASE_DEF( void )
FT_Done_Memory( FT_Memory  memory )
{
  free( memory );
}
